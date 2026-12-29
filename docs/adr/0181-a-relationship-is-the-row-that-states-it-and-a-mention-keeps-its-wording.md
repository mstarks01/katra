# 181. A relationship is the row that states it, and a mention keeps its wording

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2922](https://github.com/mstarks01/katra/issues/2922), part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 5 and
  14 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107)
  and the
  [ruling on how a relationship is stored](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053899815),
  and the maintainer's ruling of 2026-12-25 on the declaration of identity
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  whose rule 4 gives a row one identity: a relationship has a second computed
  identity beside the assertion ID, and a resolution is a record beside the
  row; [ADR 0042](0042-every-predicate-states-its-reader.md), which gives the
  resource of an `authorization-grant` no rule because the graph often cannot
  name it: a rule can read a resolution of that end, and never its wording
- **Relates to**: [ADR 0037](0037-a-flow-identity-carries-its-endpoint-types.md),
  the versioned ID of a **Data Flow**;
  [ADR 0043](0043-a-link-answer-is-closed-and-code-writes-it.md), the
  **Link Question**, whose answer writes a `represented-by` row;
  [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  the **Typed Graph** and its API; and
  [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  which keeps a fact, an assertion and an observation apart
- **Amended by**: [#3123](https://github.com/mstarks01/katra/issues/3123),
  section 3 of its design, under which a relationship names its settled rows
- **Evidence**: [experiment A and its follow-up A2](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046413637),
  [test 24](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047656239),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807),
  [experiment 29](https://github.com/mstarks01/katra/issues/2913#issuecomment-8052989535),
  each a comment on #2913. No person signed a measurement.

## Context

A **System Model** and an assertion catalog state relationships between things.
A **Data Flow** connects two elements. A catalog row of a reference-valued
**Predicate** connects its **Subject** to the subject that its value names. An
example is a component and its trust boundary in `network-membership`. An
`authorization-grant` row connects a `principal` subject to a resource. A
`credential-custody` row connects a credential to the place where it is kept.

The resource of a grant and the place of a custody row are wording. They name
no element. The corpus holds 24 grant rows and 6 custody rows of this kind. A
match by name finds one element for 14 of the 24 resources. In case 20 that
match turns access to three tables into access to the whole data store
(experiment A).

An assertion ID holds the value of its row. So the ID changes where an answer
changes the value, and the gate then refuses each fact about the grant
(experiment 29).

## Decision

### A mention and its resolution

**A mention keeps its source wording.** A mention is an end of a relationship
that a **Source** names in words, such as the resource of a grant.

**A resolution is its own record beside the row.** Code never writes an element
ID over the wording. A write over the wording changes the assertion ID of the
row. A resolution record beside the row changes no ID (experiments A and A2,
test 24).

**No code resolves a mention by a name match.** A name match can suggest an
element to a person, as the **Link Question** suggests one today. A suggestion
is never a resolution.

**A Candidate rule can read the resolution of a mention, and never its
wording.**

A resolution states these parts:

| Part | What it states |
| --- | --- |
| The relationship | The ID of the relationship that holds the end |
| The participant role | The participant role of the end in the relationship |
| The wording | The words of the mention, as the row holds them |
| The element | The element that the mention names |
| The extent | `whole` where the mention names the whole element, `part` where it names a part of it |
| The origin | The writer of the resolution |
| The support | The spans or the answer behind the resolution |

The extent keeps a narrow grant narrow. In case 20, a grant on three tables
names the store that holds them, with the extent `part`.

### A relationship

**Each relationship has these parts:**

- a stable ID inside a job;
- typed participants with participant roles;
- a direction, where one applies;
- a **Scope** and its qualifiers, where the predicate has one;
- provenance.

A participant can be unresolved: it is then a mention with its wording.

**The authoritative record of a relationship is the record that states it:
the catalog row, or the Data Flow.** A grant row with its scope is such a row
today. A consumer never rebuilds a relationship from two records that can each
be edited. So code derives the ends, their participant roles and the ID from
the record, and no second record holds them.

**Code computes the ID of a catalog row from the predicate, the participants in
the identity and the scope of that row.** The ID does not hold a value that only
describes the relationship. The reason: an answer that corrects a description
must not change the ID, and the assertion ID failed in experiment 29 for this
cause.

The participants in the identity depend on the value kind and the
multiplicity:

- **A reference predicate with several values** has the subject and the value
  in its ID. Two values at one scope are two relationships, such as two
  credentials that one flow presents.
- **A reference predicate with one value** has only the subject in its ID. The
  second end, which the value names, is a participant but not a part of the
  ID. One row holds the value at each subject and scope, so the subject and the
  scope identify the relationship. An answer that fills or corrects that end
  keeps the ID.
- **A predicate with a text value** has only the subject in its ID, whatever
  its multiplicity. The value of a grant is a description. The second end of a
  grant is its `resource` qualifier, and so it is a part of the scope.

**A row whose value names its second participant names none when the value is
`unknown` or `absent`.** It is an observation of the fact of its subject, its
predicate and its scope, and it states no end. A grant keeps its second end,
the `resource` qualifier, in its scope.

**The ID is not stored.** A reader computes it from the row, as a reader
computes an assertion ID.

**The ID is stable under each write that a job makes:** an answer, a Shared
Answer, a resolution and a second Source. A new extraction can give it a new
key, as it does for an assertion ID.

### Each relationship predicate declares its identity

**Each relationship predicate declares its participant roles, the scope, which
holds the qualifiers, its descriptive fields and its multiplicity**, by the
maintainer's ruling of 2026-12-25. The reasons:

- The predicate states its identity where a reader looks for it. No code
  infers the identity from a setting that means something else.
- A later predicate can state that a qualifier only describes the
  relationship, or that a value in words is a part of its identity.
- A change of multiplicity does not give the stored rows a new key.

**Each declaration gives the same ID as the rule above.** A test holds each
declaration of the table below in agreement with the value kind and the
multiplicity beside it. A later predicate that declares another identity changes
that test in the same change. The build of the stored addition adds the
declarations. Until then, `graph_api.RELATIONSHIPS` declares, for each predicate
of the table below, the roles of its two ends, where a row holds its second end
and whether the value is a part of the ID.
`test_graph_api.py::test_each_declared_identity_agrees_with_the_value_kind_and_the_multiplicity`
reads that declaration.

Each predicate below admits each of the five qualifier kinds of
`QualifierKind`: `principal`, `operation`, `resource`, `environment` and
`condition`. Only `authorization-grant` requires two of them. Each qualifier
of a row is a part of the identity.

| Predicate | Rows in the corpus | Subject: participant role | Value: participant role | Qualifiers in the corpus | In the ID | Descriptive | Multiplicity |
| --- | ---: | --- | --- | --- | --- | --- | --- |
| `credential-presented` | 7 | `interaction` or `principal`: presenter | `credential`: presented credential, a participant | none | presenter, presented credential, scope | none | many |
| `network-membership` | 136 | `component`: placed component | `zone`: trust boundary, a participant | none | placed component, scope | none | one |
| `administrative-authority` | 0 | `principal`: subject that administers | `component`: administered component, a participant | none | subject that administers, administered component, scope | none | many |
| `tenant-ownership` | 6 | `component` or `zone`: controlled thing | `principal`: controller, a participant | none | controlled thing, scope | none | one |
| `represented-by` | 0 | `principal`: represented subject | `component`: element that stands for it, a participant | none | represented subject, scope | none | one |
| `authorization-grant` | 24 | `principal`: holder | text: what the holder may do, a description | `resource` 24, `operation` 24 | holder, scope (with `resource` and `operation`) | the value | many |
| `credential-custody` | 6 | `credential`: kept credential | text: place, a participant in words | none | kept credential, scope | none | one |

The resource of a grant is a participant that a `resource` qualifier names in
words. The place of a custody row is a participant that the value names in
words.

**The corpus count.** The count reads the rows of these predicates in the 18
cases that have a `facts.json`. `reference_catalog` resolves the rows, and
`identity_parts` gives each ID part. The count compares 487 pairs of rows: two
rows of one predicate in one case. No pair shares an ID. A variant puts the
second end of each predicate in the ID. It also gives no shared ID, because no
subject of the corpus holds two values of a one-valued predicate at one scope.

### A fact about a relationship

**A fact can have a relationship as its subject.** A Source or an answer can
state a fact about a grant itself, such as who approved it.

**A Ground that cites a row names an assertion, and a fact names a
relationship.** A **Ground** cites a row by its assertion ID (ADR 0180), and
that ID holds the value. A fact about a relationship names the relationship
ID. So a fact about a grant stays valid where an answer changes the description
of the grant.

### What exists today, and what is built later

**A Data Flow follows these rules today.** Its ID is versioned (ADR 0037) and
holds its two ends with their participant roles, the source and the destination,
and its label. The label is a part of its identity: it names the interaction, so
two interactions between one pair of elements are two flows. A fact about a flow
has the flow as its subject, with the subject type `interaction`. The corpus
holds 96 rows about a flow. A Data Flow has no scope and no qualifiers. Read
the label with `flow_label`, never by a split of the ID.

**These parts exist today:**

- the rows of the five reference-valued predicates of `REGISTRY`
  (`credential-presented`, `network-membership`, `administrative-authority`,
  `tenant-ownership`, `represented-by`), whose value names a held subject;
- the resource of a grant, as the wording of its `resource` qualifier;
- the place of a custody row, as the wording of its value.

**The build of the stored addition starts when the first consumer needs a fact
about a relationship or a resolved end.** It has four parts:

- `relationship` as a member of `SubjectType`;
- a field on each statement of the model output that names, by its index, the
  row that the statement is about, such as an `about` field on
  `AssertionProposal`;
- a list of resolution records on the catalog;
- the declaration of identity on each relationship predicate.

The resolver computes the relationship ID from the named row, and writes it as
the subject of the stored row. The new field and the subject of the stored row
hold no assertion ID. The gate refuses a subject or a resolution that no held
row states. Nothing changes on `main` before that.

**Before the stored addition, the typed graph API exposes four things for each
relationship:**

- the ID;
- the ends with their participant roles;
- the scope;
- each unresolved end with its wording.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123), section
> 3 of its [design](https://github.com/mstarks01/katra/issues/3123#issuecomment-8168635494),
> on 2026-12-29.** The API also gives the rows of a relationship.
> `Relationship.observations` holds the assertion ID of each row, a disputed one
> among them. `Relationship.settled` names each settled row, so a reader does not
> take a disputed row for an established one. It names a row by its assertion ID
> and its origin, because two rows of one assertion ID have two origins (ADR
> 0180, section 2), and one of them can be settled alone.

The API of ADR 0179 computes them from the row, so the API needs no stored
field.

## Considered options

- **Derive the identity from the value kind and the multiplicity.** Rejected:
  the multiplicity says whether two values can both hold at one place. It does
  not say whether a value is a part of the identity, and a change of it gives
  the stored rows a new key.
- **Derive the identity that way, and declare it only for an exception.**
  Rejected: two places then decide one identity, and a predicate that needs an
  exception and has none stays silent.

## Consequences

- Nothing changes on `main` with this ADR. No ID, no stored record and no
  prompt changes.
- The stored addition changes the prompt table of the assertion pass and the
  schema that it gives a model. That is a surface that a job shows to a model.
- The stored addition adds a member to `SubjectType`, a closed set that feeds
  identity, and a declaration to each relationship predicate. So it needs a
  step of `REGISTRY_VERSION`, and a catalog stored at an earlier version does
  not load.
- The ID changes where the wording of a scope changes. No write path edits a
  scope today, so only a new extraction can cause that.
- A fact about a relationship survives an answer that changes a descriptive
  value. A **Ground** that cites the row does not, because it names the
  assertion, whose ID holds the value.
- Two grants can differ only by a condition, such as a grant to read during
  business hours and a grant to read under emergency approval. They stay two
  relationships only where the condition is in a `condition` qualifier.
  `QualifierKind` holds that kind. The prompt of the assertion pass does not
  name it today, and no row of the corpus uses it. With the condition in the
  value, the two grants have one ID, because the value of a grant is
  descriptive. A change to the prompt is not a part of this ADR.

**What reopens this decision:**

- A consumer needs a relationship to keep its ID across a change of the wording
  of its scope.
- Two grants that share a holder, a resource and an operation merge in a
  job, and no qualifier can tell them apart.
