# 173. Code builds the model of a job whose sources are diagrams

- **Status**: accepted
- **Date**: 2026-12-19
- **Effort**: [#2816](https://github.com/mstarks01/katra/issues/2816), part
  of [#2804](https://github.com/mstarks01/katra/issues/2804)
- **Supersedes**: two parts of
  [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md): the
  decision "the structure is evidence beside the text, and extraction still
  writes the model", and the rejected option "code writes the elements from
  the structure", for a job whose sources are diagrams
- **Amends**: [ADR 0001](0001-sources-replace-description.md), which ADR 0121
  reads as "extraction alone writes elements"
- **Amended by**: [ADR 0174](0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md),
  where a diagram beside a text Source takes this path too, and
  [ADR 0175](0175-the-full-system-model-is-the-one-extraction-format.md),
  which removes the `compact-v4` transport, so each deployment takes this path
- **Relates to**: [ADR 0059](0059-the-critic-rules-each-draft-and-rejects-no-duplicate.md)
  and #2809, whose critic batches give the mechanism of the calls

## Context

`extract` writes one answer for the whole system, and its output grows with
the number of elements, flows and trust boundaries. On `gemini-3.8-flash`,
at the worst measured rate, one call reaches 75% of its cap at about 32 parts
(#2804). The #2804 design cuts a text source into sections, but it never cuts
a diagram.

For a diagram, most of that output is a copy of facts that code holds.
Mermaid's parsers give each node, group, junction and edge, with its label
and its diagram line (ADR 0121). The model copied each node into an element
and each edge into a flow, and the gate then checked the copy against the
same structure.

ADR 0121 rejected "code writes the elements from the structure", because a
wrong shape would become a wrong type with no judgement. That reason is about
the type, and not about the copy.

## Decision

**A job whose sources are diagrams takes this path.** Each Source that is
not the answers Source must be a `diagram` that Mermaid's parser read.
A deployment on the `compact-v4` transport keeps one call.

> **Amended by [ADR 0174](0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md).** Each diagram that Mermaid's parser read takes this
> path, also beside a text Source. `katra.sections.extract_plan` decides it,
> and the admission and the `extract` callback both read the plan. The text
> of the job goes to its own calls, and code merges the code-built model with
> their models. A diagram that the parser refused, and a confirmed image
> reading, each go to a text call as one section.

**Code decides each fact that the structure states:**

- one element for each node, named by `node_names` (the label, or the part
  before its first colon or bracket), with the rest of the label in
  `description`;
- one data flow for each edge between two nodes, in the direction of its
  arrow, named by the same rule over the edge label;
- the citation of each element: its diagram line, and the diagram's label;
- the trust zone of each element: the nearest group above it that the model
  rules a trust zone;
- for each diagram whose groups the model rules no trust zone, one `network`
  trust boundary that holds each element that the diagram draws first;
- a zone of its own for each group that the model rules a zone and for each
  diagram with no zone: where a name derives an ID that another zone holds,
  the zone takes the first free name of `<name> 2`, `<name> 3` and so on;
- an `element_type` Assumption where the row says that the diagram does not
  state the type.

**A model decides only what the structure cannot state**, in one row for each
part: the type of a node and whether the diagram states it, whether a group
is a trust zone and its kind, the direction of an edge with two arrowheads or
none, the name of an edge with no label, the node at an edge end that is a
group or a junction, the `interface_kind` of a process, and the technology,
the protocol, the operations and the assets that a label can state. Each
field is a member of a closed set or a span of a label. Code checks each span,
and a value that is no span of its label stays `unknown`. `exposure`,
`data_classification` and the three controls stay `unknown`, because a
diagram does not draw them. `interface_kind` is decided because the ASVS
precondition reads it: an `architecture-beta` edge has no label, so with no
protocol and no interface kind the precondition is `undecidable` and no ASVS
lane runs.

**The rows come in batches of 14 parts.** The size follows the rule of the
critic batch size: 16,384 tokens divided by the highest measured output for
each part, 1,128 tokens. The batches are a model callback of the `extract`
node, so the node keeps its name, its tier, its metering and its typed
failures. Each batch call asks the model for the rows schema, so the
adapter's schema re-ask checks the rows. A batch whose answer holds no text
fails the job, as an empty answer of the one call does. So do rows that do
not answer each part of their batch once. On the `full` transport the
instruction digest holds the batch instruction and the batch size.

**The admission applies three named checks before any model call.**

1. **The name check** refuses a diagram with a node whose label has no ASCII
   letter or digit (`DiagramNodeUnnamed`). No element can take a name that
   the gate matches for that node, on any path. The refusal names the node
   and tells the submitter to give it an ASCII name. It is a refusal of the
   input, and the job never starts.
2. **The element check** refuses diagrams that need more than `MAX_ELEMENTS`
   elements (`DiagramElementLimit`). The count is the fewest elements that
   pass the gate: groups of nodes whose names share no slug, and the pairs of
   groups that an edge joins. So this check refuses only what the gate
   refuses.
3. **The part check** refuses a job on this path whose nodes, groups and edge
   pairs pass `MAX_DIAGRAM_PARTS`, twice `MAX_ELEMENTS` (`DiagramPartLimit`).
   A group that is no trust zone gives no element, so this check can refuse a
   job that the gate would admit. It holds `extract` to `MAX_DIAGRAM_BATCHES`
   calls.

The admission also counts each batch prompt: the sources, the batch
instruction and the rows of the largest batch must fit the model of
`extract`. The reservation counts the rows of each batch once, and it counts
`MAX_DIAGRAM_BATCHES` calls of `extract` only on the `full` transport, where
`batched_nodes` holds its batch row. A `compact-v4` deployment reserves one
call.

## Consequences

- The output of one call no longer grows with the diagram.
- The names, the flows and the citations match the gate's rule of ADR 0121
  each time. 52 corpus diagrams (the export, the `architecture-beta` set and
  the drawn set) each pass the gate with fixed rows, offline, with each node
  typed a process; a test builds each node type and each entity kind.
- Each batch sends the prompt, the sources and the structure again.
- The token reservation counts `MAX_DIAGRAM_BATCHES` calls for `extract`.
- An edge with two arrowheads or none can give two flows, so the gate can
  still refuse a model that passes the element check.
- A diagram with a node whose label has no ASCII letter or digit is refused
  at the admission, on any path, before any model call.
- The effect on report quality is not measured. It needs paid runs on the
  three diagram sets.

ADR 0174 decides ADR 0001's rule for a job with a diagram and a text
Source: the code-built model is one more part of the merge, with no
precedence.

## Considered options

- **Code types each node from its shape or icon.** Rejected for the reason of
  ADR 0121: a flowchart shape has no fixed meaning, and a person can draw the
  wrong shape.
- **One `extract` call with the structure as a closed roster.** Rejected: the
  output still grows with the diagram.
- **A typed failure above 32 parts** (#2804 ruling 6). Dropped by the
  rulings of step (b): on the `full` transport a diagram never reaches a text
  call.
