# 162. A confirmed image reading is a typed field of its Source

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: the image-upload map [#2573](https://github.com/mstarks01/katra/issues/2573),
  tickets [#2569](https://github.com/mstarks01/katra/issues/2569),
  [#2572](https://github.com/mstarks01/katra/issues/2572) and
  [#2578](https://github.com/mstarks01/katra/issues/2578)
- **Relates to**: [ADR 0001](0001-sources-replace-description.md), whose
  Sources carry equal weight and whose extraction alone writes elements;
  [ADR 0119](0119-a-source-names-the-owner-file-it-copies.md), whose
  `owner_file_id` the service sets and refuses from a caller;
  [ADR 0121](0121-mermaid-s-own-parsers-read-a-diagram-s-structure.md), whose
  gate checks nodes and edges but no type and no group

## Context

A model reads an uploaded diagram image once into a typed DFD: nodes with a
type, edges with a direction, and groups with a kind. A group is a trust zone
or a plain group, and a group can sit inside another group. A person checks
the reading against the image, corrects it and confirms it. The reading then
becomes a `diagram` Source.

STRIDE reads one fact from zones: whether the two ends of a data flow are in
different zones. The System Model's trust boundaries are flat. A zone inside a
zone and a plain group change no analysis.

ADR 0121 checks no type and no group, because a hand-drawn shape or group has
no fixed meaning. A confirmed reading states each type and each zone kind, and
a person confirmed them. The gate can check them only if it can tell a reading
from a hand-drawn diagram, and only if it reads the facts that the person
confirmed.

## Decision

**Code flattens the model's groups when the model reads the image.** The model reports the groups
that it sees, nested ones and plain ones too. Before the person sees the
reading, code gives each node the nearest trust zone group that contains it,
drops each plain group, moves an edge end at a plain group to that group's
nearest trust zone group, and makes each trust zone stand alone. A trust zone
group is a `trust_zone` group or a `network` group: a `network` group is a
cloud shape that stands for a network, such as the Internet. The reading
that the person checks and confirms holds flat trust zones only. A fixed rule
over known facts places each node, so code applies it, and the model does not.

**Each edge end is a node before the person confirms.** A System Model data
flow ends at an element, never at a trust boundary. Code points an edge end at
a trust zone to the one node in that zone. When the zone holds no node, code
adds a node in the zone, named after it, and points the end there. The added
node in a `network` zone is an `external_entity`, because a node that a
network stands for is outside the drawn system; in any other zone it is
`unknown`. When a node already holds that name, code adds no node, and the end
stays for the person. When the zone holds two or more nodes, the person points
the end at one of them, or adds a node of type `unknown` in the zone.

An edge end at a plain group with no trust zone group above it follows the
same rule. Code points it at the one node in the group, or adds one unplaced
node of type `unknown` named after an empty group. When a node already holds
that name, or the group holds two or more nodes, the end stays for the person.

The draft marks each end that these rules point or leave open, with the zone
or group that the image drew it at, and each node that they add. For each
plain group that an open end names, the draft lists the nodes in the group
once. The page lists each mark for the person to check. It refuses a confirm
while an end is not a node, while the mark of an added node stays, and while
the reading holds more elements, trust boundaries and data flows than a System
Model may. The person accepts, changes the type of, or deletes each added
node, and each of these drops its mark. The confirm drops the other marks. The confirmed reading records no field for the origin of an end: a
confirmed end is the person's claim.

**The typed DFD is a field of the Source.** A `diagram` Source from a
confirmed reading carries the typed DFD beside its text. Code writes the
Mermaid text from the field, with the convention of `katra.mermaid`, and never
takes the text from outside. The service sets the field from the store and
refuses a submitted Source that carries one, as it refuses `owner_file_id`.

**Extraction and the gate read the field.** The fence after a reading's text
holds the typed DFD as JSON, in the place of the parser structure. The ADR
0121 parser does not run for a reading. Beyond the checks of ADR 0121, the
gate checks the type of each node that is not `unknown`, and the zone of each
element that the reading places. The zone of an element is the trust zone that
its node names. A node that names none states no zone.

**A difference is repaired, or it is a conflict.** The gate reports a type or
zone that differs from the reading as a validity issue, so the Repair Pass
gets it. Extraction may differ from the reading only where it records a
conflict with another Source: `unknown` for a zone, and for a type an
Assumption on the element whose `attribute` is `element_type` and whose text
names the label of another Source. `element_type` is a closed set of its own
beside the attributes an Assumption may name, because the type is no
attribute and holds no value. An Assumption on another attribute says nothing
about the type, so it records no type conflict. The reading does not outrank another
Source.

**A zone conflict is an Assertion conflict.** Code writes a
`network-membership` row, with the `origin` `reading`, for each zone the
reading places, and code drops the assertion pass's zone proposals from that
Source. `conflicts()` finds a disagreement with the rows of another Source,
and the Early Question for the open zone lists each value, its Source and its
quote. An Element ID holds the type, so two rows cannot disagree about the
type of one subject. A type difference stays an Assumption, and no question
asks about it.

## Consequences

- A hand-drawn `diagram` Source works as before. Only a reading carries the
  field.
- A reading costs no Node start.
- The extraction prompt has a second form of diagram evidence, so its guidance
  has a branch for a reading.
- Extraction judges whether another Source disagrees. A wrong judgement can
  hide a slip as a conflict, or hide a conflict by obeying the reading.
- With `KATRA_ASSERTIONS` off, no rows exist. A zone conflict is then an
  ordinary open-fact question, and the page says that this deployment does
  not compare Sources.
- A type conflict reaches the report only, after the analysis.
- The model's output schema keeps `parent` and the `group` kind, which the
  stored reading drops. Each reading pays their tokens.
- Each edge of a confirmed reading ends at a node, so the gate checks each
  edge. A node that code adds for a zone end has type `unknown`, so the gate
  checks its zone and not its type.
- The report cannot show that the image drew an end to a zone, because the
  reading records no origin for an end and a direct upload keeps no image.

## Considered options

- **The gate reads types and zones back from the Mermaid shapes.** Rejected:
  the gate would decide from shapes alone whether a diagram is a reading, so a
  hand-drawn diagram with the same shapes would get checks that nobody
  confirmed.
- **The gate always enforces the reading.** Rejected: the reading would
  outrank the other Sources, against ADR 0001.
- **The model's schema has no nesting, and the model gives each node its
  innermost trust zone.** Rejected: that moves a fixed rule into the model,
  and a model can apply it wrongly where code cannot.
- **The gate checks no type and no zone, and code asks about each
  difference.** Rejected: each careless slip of extraction would become a
  question, and a slip has no Source to show beside its value.
