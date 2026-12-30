# 180. A fact, an assertion, an observation, a projection and a question stay apart

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2921](https://github.com/mstarks01/katra/issues/2921), part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 3
  and 4 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107),
  the [amendment to rule 3](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050956521),
  the
  [ruling on superseded observations](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053773993),
  and the maintainer's rulings of 2026-12-25 on the six points of this ADR.
  Section 5 states the rulings of 2026-12-27 on
  [#3033](https://github.com/mstarks01/katra/issues/3033).
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  on what its objects and its rule 4 call one assertion;
  [ADR 0046](0046-every-open-fact-is-asked-and-code-writes-the-answer.md),
  where an answer replaces a row and a note says who gave a value;
  [ADR 0163](0163-an-answer-is-the-adjudication-of-a-conflict.md), where an
  answer removes each row of a `CROSS_CONFLICTS` pair that disagrees with it;
  [ADR 0043](0043-a-link-answer-is-closed-and-code-writes-it.md), where a
  link answer replaces the `represented-by` row of the sources;
  and [ADR 0125](0125-a-control-fills-only-an-open-fact.md), on an own answer
  that contradicts a fact that a Control gives to another question
- **Relates to**: [ADR 0041](0041-an-unchecked-assertion-informs-and-a-rejected-one-supports-nothing.md),
  whose guard this names as a condition of a projection;
  [ADR 0075](0075-the-assertion-pass-runs-by-default.md), which runs the
  assertion pass by default;
  [ADR 0117](0117-each-question-kind-facet-is-a-predicate.md), whose
  Question Kind is one form of a question;
  [ADR 0125](0125-a-control-fills-only-an-open-fact.md), whose rung of an
  answer gives the origin of an attribute value;
  [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  whose typed graph API is the one reader that this decision needs; and
  [#2918](https://github.com/mstarks01/katra/issues/2918), the projected
  model that the gate refuses
- **Evidence**: [test 19](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046743495),
  [test 21](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047311894),
  [test 22](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047142013),
  [test 24](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047656239),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807),
  [experiment 28](https://github.com/mstarks01/katra/issues/2913#issuecomment-8052731775)
  and [experiment 32](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053224100),
  each a comment on #2913. No person signed a measurement.
- **Amended by**: [#2953](https://github.com/mstarks01/katra/issues/2953) and
  [#2990](https://github.com/mstarks01/katra/issues/2990), under which an answer
  to an attribute removes no row, and the consumers read the observations of the
  typed graph
- **Amended by**: [#3053](https://github.com/mstarks01/katra/issues/3053), by
  the maintainer's ruling of 2026-12-28, under which a superseded row moves to
  its own list and no row of the entries carries a mark
- **Amended by**: [#3091](https://github.com/mstarks01/katra/issues/3091), by
  the maintainer's ruling of 2026-12-28, under which an answer to `exposure`
  writes an `internet-exposure` row in a job with a catalog; and by its
  findings G05 and G07 on 2026-12-28, under which the gate refuses one
  observation and not each row of its assertion ID, and the typed graph API
  gives a projection the status `qualified` or `guarded`; and by its design
  item 3 on 2026-12-28, under which a Report keeps the extracted value and the
  outcome of each projection (section 6)
- **Amended by**: [#3123](https://github.com/mstarks01/katra/issues/3123), on
  2026-12-29, under which a set of answers applies in whole or not at all
  (section 5), and the record names the versions of the rules that give a
  **Candidate** (section 6)
- **Amended by**: [ADR 0185](0185-a-lane-agent-states-which-candidates-a-claim-answers.md),
  under which the record states the link from a **Claim** to a **Candidate**
  that a lane agent stated (section 6)
- **Amended by**: [#3142](https://github.com/mstarks01/katra/issues/3142), item
  5, under which a load refuses a block that states such a link and holds no
  version of its rules (section 6)

## Context

The System Model and the assertion catalog hold one fact in two places: an
attribute of an element, and the rows of the catalog that reach it. Code keeps
the two in agreement on each write path that test 21 ran. Two parts of that code
have no rule in an ADR or in the glossary:

- **What an answer settles.** An answer to the attribute `authentication`
  removes each unscoped row of both predicates that project into it,
  `authentication-mechanism` and `credential-presented`
  (`fact_writes.fact_rows`). Over the corpus, 40 answers remove a row of a
  Source in this way (experiment 28). No table says that an answer to the
  attribute settles each predicate.
- **How a value settles.** Experiment 32 wrote a second implementation of the
  settle logic from the ADRs. It needed rules that exist only in code: the value
  that says a control is not there, the text of a qualified `unknown`, and the
  effect of the gate on the projected model.

Six consumers read a row by the attribute that its predicate projects into, and
so lose the original predicate (experiment 28). Two of them are
`claim_identity.row_controls`, which maps each row to the projected attribute,
and `open_facts.fact_routes`, which sends each unscoped row to the question of
its attribute.

> **Amended by [#2990](https://github.com/mstarks01/katra/issues/2990) and
> [#2953](https://github.com/mstarks01/katra/issues/2953).** An answer to an
> attribute removes no row. `fact_writes.fact_rows` moves each row of a Source
> behind the attribute that `assertions.attribute_answer_supersedes` names to
> `AssertionCatalog.superseded`, and the row stays in the catalog with its
> value (section 5), in that separate list and not among its entries. The consumers of
> experiment 28 read the observations of the typed graph, and each observation
> keeps its original predicate. `row_controls` and `fact_routes` keep the map
> of a row to its attribute.

## Decision

### 1. Five things stay apart

The graph contract keeps a fact, an assertion, an observation, a projection and
a question apart. Each exists in the code today under another name, so this rule
adds no mechanism.

| Concept | What it is | Where it exists today |
| --- | --- | --- |
| **Fact** | A subject, an original predicate or an attribute of an element, and a scope | The place of a catalog row: its subject, predicate and scope (`assertions.place_identity`, which spells `identity_parts` with the value `unknown`). An attribute of an element: its attribute fact. |
| **Assertion** | One value of a fact that one or more catalog rows state. The assertion ID names it. | The ID that `assertions.assertion_id` computes from the predicate, the subject, the scope and the canonical value |
| **Observation** | One value that one origin states, with its support and its assessment. A fact can have several. | One row of the catalog (`assertions.Assertion`, whose `origin` names its writer). The value that extraction wrote to an attribute, which has no assertion ID. |
| **Projection** | Which attribute an observation informs, and under what condition | `Predicate.projects_into` in `REGISTRY`, read through `projected_attribute`; `PROJECTION_EFFECT`; `project` and `apply_projection` |
| **Question** | The group of facts that one answer can settle, with the direction of each effect | A Question Kind and its parts (`QUESTION_KINDS`); an Early Question and a Fact Question, each keyed by an `UnknownKey`; a Link Question, keyed by the folded wording of a principal |

The assertion level applies to catalog rows only, by the maintainer's ruling of
2026-12-25. The value that extraction wrote to an attribute is an observation of
the **attribute fact** of that attribute, and it has no assertion ID. A
**Ground** cites a row by its assertion ID, as an `assertion` or an
`unknown-assertion` ground. It cites an attribute by its element and its
attribute, as an `unknown-attribute` or an `absent-attribute` ground, as it does
today. In both cases the typed graph API (ADR 0179) returns each observation
with its origin.

The attribute fact is not a fact of a predicate. Where two predicates project
into one attribute, no rule can choose the predicate that owns the extracted
value, and an observation of both predicates states a value that no Source
stated (experiment 28).

### 2. Two observations can state one assertion

Two rows with one assertion ID are two observations of one assertion where their
origins differ. The gate refuses two rows with one assertion ID only where they
have one origin. The resolver merges two Sources of one writer that state one
value into one row with two spans, as it does today. An answer row cannot take
that path, because the `Assertion` model refuses an answer row with a span of
another Source, and a row of a Source with a span of the answers Source.

The reason is the rule of section 5. With a kept row, an answer that repeats
its value gives two rows with one ID. A gate that refused any two rows with one
ID would report `duplicate-assertion`, and `quarantine` removes each row whose
ID a refusal names. Both rows have that ID, so both would leave the catalog, and
the catalog would lose the answer too. The state is common: an answer to a
conflict question usually picks the value of one Source.

The check of the gate is `assertions._identity_issues`. A reader of the rows of
one ID reads each row of the ID (`assertions.rows_by_assertion`), and the typed
graph API gives each observation of the assertion.

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), finding
> G05, on 2026-12-28.** The gate names the observation that an issue refuses, by
> its assertion ID and its origin (`assertions.GateIssue`), and
> `assertions.quarantine` removes that row only. So an answer stays where a row
> of a Source with its ID repeats, has a bad span, or has a premise that is no
> assertion. A Report stores the issue with no origin. The rule for a superseded
> row (section 5) still removes each row of the ID.
>
> The gate decides the support of each observation too
> (`assertions._circular_issues`). A row has support where it names no premise,
> or where each premise names an assertion that a row supports with no help from
> the ID of this row. A premise that names no row of the entries does not count
> here: a superseded row is a legal premise, and a missing one is a
> `dangling-premise`. The gate refuses each other row as `circular-support`, a
> row that rests on a circle too. The order of the rows changes no result.

### 3. The key of a fact uses the original predicate

The key of a fact holds the original predicate, never the attribute that the
predicate projects into. Two predicates that project into one attribute are two
facts. Today, only `authentication` has two: `authentication-mechanism` and
`credential-presented`. Each other attribute that a predicate projects into has
one predicate.

A consumer that groups facts by attribute can still read each original predicate
and each observation behind the group. `assertion_id` and `place_identity`
already hold the predicate. The six consumers that read a row by its projected
attribute move behind the typed graph API, and the API gives them the predicate.

### 4. An answer settles another fact only where a pair is listed as equivalent

The attribute is a way to send an answer to its fact. An answer to one fact
settles another fact only where the two are listed as equivalent, and the
direction of the effect is written down. No code assumes that a projection runs
in reverse, or that one settled part settles its group.

**The group of an attribute question comes from the registry.** The group is the
attribute fact and each predicate fact that projects into the attribute, read
from `projects_into`. By default, an answer settles the attribute only. A table
row exists only for a pair that is listed as equivalent. The reason: the
registry already holds the link, and a full table states it a second time.

**The reverse direction is forbidden unless a pair is listed as equivalent.** A
projection runs from a predicate fact to its attribute fact. The reverse runs
only for a listed pair. The list holds one pair: the attribute `exposure` with
the predicate `internet-exposure`. The list holds a pair only where the two
share one set of terms, and code checks that: the terms of the predicate in
`REGISTRY` and the values of the attribute in the System Model schema are one
set. The list does not hold `authentication` with its two predicates, because a
mechanism text and a credential reference are not the terms of one attribute.
The reason: a pair that someone omits costs one repeated question, and a wrong
pair costs a fact that the answer did not state.

Today the tables that state an effect between facts are `projects_into` with
`PROJECTION_EFFECT`, `CROSS_CONFLICTS`, `FIELD_CAPABILITIES` and
`EQUIVALENT_FACTS`.

Test 24 measured the one direction that the writers apply today. An answer "yes"
to the part `internet` of `reachability` settles `exposure` in 24 of 24 cases
with a catalog. An answer to `exposure` never settles the part.

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), findings
> G02 and G04.** In a job with a catalog, an answer to `exposure` writes an
> unscoped `internet-exposure` row with the value of the answer
> (`fact_writes.fact_rows`). So the answer settles that predicate fact, which is
> the part `internet` of `reachability`, and the last sentence above does not
> hold. The Evidence Catalog does not offer the row, because the attribute
> carries its value (`assertions.offered`). No other attribute answer writes a
> row, also where the catalog holds a scoped row behind the attribute. The
> maintainer accepted this on 2026-12-28.

### 5. An answer does not delete an observation of a Source

An answer adds an observation and adjudicates. Where an answer supersedes a row
of a Source, the row leaves the entries of the catalog and enters a separate
list of the catalog, `AssertionCatalog.superseded`, with its value, by the
maintainer's rulings of 2026-12-27 on
[#3033](https://github.com/mstarks01/katra/issues/3033). So the record keeps
the row, and a reader of the entries cannot see it: a superseded row settles
nothing, and no lane can cite it.
An answer that repeats the value of a row of a Source does not supersede it: the
answer and the row are two observations of one assertion (section 2).

Which rows an answer supersedes depends on the kind of answer, by the
maintainer's rulings of 2026-12-25. An answer to a row has one rule, and an
answer to an attribute has another.

**An answer to a row.** An assertion answer is at the place of its row: the same
predicate, subject and scope. It adjudicates, as ADR 0163 states, and it
supersedes each row at its place that disagrees with it (`assertions.disagree`),
free text included. The reason: the person saw the value of the row and answered
that exact place, so the answer replaces the row explicitly. Example: an answer
"TLS 1.2" to the question about a `transport-encryption` row "TLS 1.3"
supersedes that row.

**An answer to an attribute.** A person gives an attribute answer without sight
of the rows behind the attribute, so its rule is narrower. It supersedes a row
behind the attribute in two cases only:

1. One of the two states presence and the other states absence.
2. The predicate of the row holds one value, both state presence, the two values
   differ, and the value is a reference or a fixed term, so that code can
   compare the two exactly.

It supersedes no row in the other cases:

- Both state presence, and the predicate holds several values.
- The predicate holds one value in free text. Both rows stay, and a person sees
  both in the report with their origins. The reason: two spellings of one value,
  such as "TLS 1.2" and "TLSv1.2", give a false conflict, and a rule that
  compares free text supersedes a row that agrees with the answer.

Examples:

- An answer "authentication: none" supersedes a row that states OAuth (case 1).
  So a row that states the opposite of the answer never reaches a lane (tests 19
  and 21).
- An answer "mutual TLS" stays beside a row that states OAuth, because
  `authentication-mechanism` holds several values.
- An answer `trust_zone: boundary:dmz` supersedes a `network-membership` row
  that names another trust boundary, because an element is in one trust boundary
  (case 2).
- An answer "TLS 1.2" stays beside a `transport-encryption` row "TLS 1.3",
  because the value is free text.

**The present scope of case 2.** Three predicates that project into an attribute
hold one value with a reference or a fixed term in `REGISTRY`:
`network-membership` (a reference, into `trust_zone`), `internet-exposure` (the
terms `internet-facing` and `internal`, into `exposure`) and
`data-classification` (the terms `public`, `internal` and `confidential`, into
`data_classification`). `credential-presented` holds a reference but several
values, so case 2 does not reach it. `authentication-mechanism`,
`transport-encryption` and `storage-encryption` hold free text. For `exposure`
with `internet-exposure`, the equivalence of section 4 governs: the answer is an
observation of the predicate fact too, so `disagree` supersedes a row with the
other term, and case 2 gives the same result.

**The reader.** `assertions.attribute_answer_supersedes` is the one reader of
the two cases of an attribute answer. It reads these parts, and the
multiplicity and the value kind of the predicate in `REGISTRY`:

- The state of each side: `analysis.held_state` reads the attribute, and
  `assertions._value_state` reads the value of a row as `_graph_spelling` spells
  it (a row that states absence becomes `none`). Each side reads `stated`,
  `absent` or `unverified`, and `unverified` is neither side.
- The opposite-state comparison: `assertions.contradictions` compares an
  attribute with a group of rows, not with each row. It reports a pair only
  where all unscoped rows that state the value (`_value_rows`) read one state
  and the attribute reads the opposite.

A scoped row is not behind the attribute, so an attribute answer supersedes no
scoped row, by the maintainer's decision of 2026-12-26 on
[#2990](https://github.com/mstarks01/katra/issues/2990). An answer to
`exposure` supersedes an `internet-exposure` row that states no value, because
the equivalence of section 4 puts the answer at the place of the predicate fact
too, by the same decision.

**The writer.** An attribute answer writes the attribute
(`fact_writes.answered_model`), and `fact_rows` moves each row of a Source that
the reader names to the list. For a pair of `EQUIVALENT_FACTS`, `fact_rows` also
writes an unscoped row of the predicate with the value of the answer. An
assertion answer writes a row at its place, and `fact_rows` moves each row of a
Source there that states no value or disagrees with the answer
(`fact_writes._settled_by`). A row that has the identity of the answer stays in
the entries. Each run applies every answer again, so `fact_rows` reads the rows
of both lists as one (`fact_writes.every_row`) and divides them again. So in a
resumed job, a row that a revised answer no longer supersedes comes back to the
entries. Only the answers of the present run decide which rows are superseded,
so a second identical save changes neither list. The answer "I don't know"
writes no row, and the row that an earlier answer to the same attribute or the
same place wrote goes. Each row of a Source that only the earlier answer
superseded comes back to the entries.

**The assertion ID decides whether two values are one value.** The settle
rules, the conflicts, `fact_rows` and the correction of a speaker compare the
canonical values of `identity_parts`. Free text in another case or spacing is
one value. A term and a reference compare exactly. Each row keeps its own text,
and a conflict gives each value once, in the text of its first row.

**A link answer deletes no row of a Source**, by the standing instruction of
the maintainer of 2026-12-26 on
[#2996](https://github.com/mstarks01/katra/issues/2996). A link answer writes a
`represented-by` row on each principal that it names (`links._link_rows`), and
the rows of a Source there stay. `fact_rows` moves each of them that states no
value or disagrees with the answer to the list, all or none for each assertion
ID. A row that names the element of the answer stays in the entries, and so
does a row of another scope, because the answer is at the unscoped place. An answer row of an
earlier run is written again in its place.

**A row that repeats the value of the answer stays in the entries, and the
rows of one assertion ID are superseded all or none**, by the standing
instruction of the maintainer of 2026-12-26. The reason: the rule "an answer
also supersedes each row at its place that states no value" and the rule "an
answer that repeats the value of a row does not supersede it" give two results
for such a row, and the rows of one ID state one value. So where one row of an
ID stays live, `fact_rows` moves no row of the ID.

> **Amended by [#3053](https://github.com/mstarks01/katra/issues/3053).** The
> ruling of 2026-12-26 on a row that repeats the value of the answer sets no
> mark on a row. A superseded row moves to `AssertionCatalog.superseded`, and no
> row of the entries carries a mark. The maintainer accepted this wording on
> 2026-12-28.

**Only the writer and the validity gate read the list**, by ruling 1 of
2026-12-27. The gate (`assertions._supersession_issues`) refuses a row of the
list with the code `superseded-without-answer` in three cases, and
`assertions.quarantine` removes it:

- No answer can have superseded it: no answer row at its subject and scope is
  at its place while it states no value, or disagrees with it, and no answered
  attribute reaches it. The reason: a row in the list that no answer
  supersedes takes an Observation of a Source away from each reader.
- It is an answer row. The reason: no answer supersedes an answer.
- A row of the entries has its assertion ID. The reason: the rows of one ID
  state one value, so they are superseded all or none.

The gate checks no other part of a row of the list, such as its spans, because
no other reader reads it. A row that the writer brings back to the entries
meets each check there.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123),
> section 4, on 2026-12-29.** A set of answers applies in whole or not at all.
>
> - **The service tries the whole set on a copy.** Before a save, a draft or a
>   start, `AnswerState.answer` builds the result of every answer that the job
>   would hold: the answers of the request, the earlier answers and each fact
>   of a Control. `links.tried_losses` takes the steps of the run in their
>   order: `fact_writes.answered_model`, the validity gate of the model, and
>   `links.answered_record`, which writes the rows and runs the gate.
> - **The service refuses the whole request** where the gate removes a row of
>   an answer, where the record loses a row of a Source that it keeps without
>   the answers, or where the answers bring an issue to the System Model. The
>   refusal names the first three answers at fault and counts the others, and
>   nothing is stored.
> - **An old fault blocks no other answer.** A save compares with the answers
>   that the job holds. The start of a follow-up compares with the answers of
>   the run of its report. The continue of a pause compares with nothing,
>   because the submitter can change each answer there. Where the held
>   answers lose the whole catalog, such as over the subject limit, a save of
>   another answer lands too.
> - **A loss in the run of a resumed job is a defect of the service.** The run
>   fails with `links.AnswersLostError`, and drops no answer in silence. It
>   fails on no row that the record names as quarantined already. A run that
>   builds its own catalog, such as the `answered` mode of the evals, has no
>   record that the answers were tried on, so no loss fails it. An answer that
>   another answer keeps out fails no run either: the run of a follow-up can hold
>   a pair that the run of its report held. An `unmatched-answer` issue names the
>   place.
> - **Two answers can state one fact through two questions**, such as a link
>   answer and an answer to an open `represented-by` row. The service refuses
>   the whole request where the two cannot both hold, and the refusal names both
>   questions. Two terms, two references or two free texts of a predicate of one
>   value cannot both hold at one place. An answer to an attribute and an answer
>   to a row behind it cannot both hold in the two cases of an attribute answer,
>   above. A "no" to a part of a Question Kind agrees with each value that no
>   answer to the part writes: records that name only an intermediary do not
>   record who performed each action.
> - **The check of two answers needs no catalog**
>   ([#3142](https://github.com/mstarks01/katra/issues/3142)). The run of a job
>   with no catalog writes no row, so an answer loses none there. The trial
>   writes the answers of such a job into an empty catalog, which it discards,
>   and reads only the pairs that cannot both hold. An example is the answer
>   "internal" to `exposure` beside "yes" to the part of `reachability` that
>   asks about the internet. An accepted part still projects into no attribute
>   (section 6).
> - **The check reads a correction of a final report too**
>   ([#3142](https://github.com/mstarks01/katra/issues/3142)). It tries the
>   answers that the run of the report read, with each correction over them, and
>   refuses only two answers that cannot both hold. The analysis does not run
>   again (ADR 0054), so a correction loses no row. A pair that the report holds
>   already blocks no other correction, and a correction of one of the two
>   answers ends it.
> - **An answer can hide a pair behind it.** An answer to `exposure` and an
>   answer to its row can state one value, and a part of `reachability` another
>   one. The check then names only the pair with `exposure`. Where `exposure`
>   goes back to "I don't know", the pair of the row and the part is new to the
>   check, and the service refuses the request. The request that changes the
>   part too applies. In the same way, a new answer to the row that contradicts
>   the part applies while the job holds the pair with `exposure`. This holds
>   for a save at a pause and for a correction.
> - **Two answers that can both hold apply.** An answer to a row behind an
>   answered attribute writes its row beside the answer to the attribute.
>   Where the two answers state one thing, one row states both.
> - **A fact of a Control is one of the answers.** An own answer to the same
>   question replaces it (ADR 0125), and for a question in parts it replaces only
>   the parts that it answers. Where the two answer different questions and
>   cannot both hold, the service refuses the request too, by the maintainer's
>   ruling of 2026-12-29. The submitter then changes the own answer, answers the
>   question of the Control, or unticks the Control.
> - **A link that a Source settles stays.** Where a Source links one spelling of
>   a principal, a link answer reaches the other spellings only.
> - **An answer whose place the catalog does not hold is no loss.** It writes
>   no row, and an `unmatched-answer` issue names it.
> - **A write from an older revision lands nowhere.** The store writes only at
>   the revision that the request read, under a lock on the row of the job.

### 6. The origin of an attribute value and the state of a question

**The origin of an attribute value is derived.** The typed graph API derives it
from `AnswerState.fact_origin` (the one reader of the rung of an answer, [ADR
0125](0125-a-control-fills-only-an-open-fact.md)), the projections that
`apply_projection` applied, and the Assumptions. The record stores no rung.
The reason: a second stored copy is a second reader of one rule.

**The System Model names each attribute that an answer settled**, by the
maintainer's decision of 2026-12-26 on
[#2990](https://github.com/mstarks01/katra/issues/2990). The field
`SystemModel.answered` holds each pair of an element and an attribute, and no
value. `fact_writes.answered_model` writes it, the gate checks that each pair
names an element of the model and an attribute of its type, and
`system_model.answered_places` is its one reader. No projection writes an
attribute that the field names (`assertions._active`), so a row of a Source
that stays live beside an attribute answer does not write over the answer. The
gate accepts a superseded unscoped row behind such an attribute. The typed
graph API gives such a projection the status `answered`. The field states which
attribute an answer settled, and `AnswerState.fact_origin` states the rung of
each held answer; a test holds the two against each other. The note in the
prose of an element says that a submitter gave a value, and no code reads a
fact from it. A follow-up finds the note by its text to replace it
(`fact_writes.with_current_notes`).

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), design
> item 3, on 2026-12-28.** The maintainer said "Consider the design items too"
> and "Changing the schema is OK if warranted". A Report keeps what a
> projection did, because the projected model alone cannot give it. In the 18
> corpus cases with a catalog, 22 of 278 projections write over a value that
> extraction stated. These are reference models, so the rate in real jobs is
> not measured.
>
> - **The System Model keeps the extracted value.** The field
>   `SystemModel.extracted_values` holds the value that extraction wrote on
>   each attribute that a projection or an answer writes, and on the notes that
>   an answer writes on. `assertions.with_extracted_values` is its one writer.
>   `apply_projection`, `fact_writes.answered_model` and
>   `fact_writes.with_current_notes` call it. An entry never changes, so a
>   follow-up that starts from the model of a Report keeps the value of the
>   first extraction.
> - **The assertion record keeps the outcome.** The field
>   `AssertionRecord.projections` holds the status and the gate codes of each
>   projection. `RecordGraph.projection_outcomes` computes them from the
>   extracted model, and `prepare` stores them. The checkpoint of a paused job
>   holds none, because no projection ran. The outcome is that of the run that
>   wrote the Report. A follow-up projects over the model of the earlier Report,
>   so an attribute with the status `held-back` or `rejected` can hold the value
>   that the earlier run wrote.
> - **The record leaves out what code can compute again.** The proposed value,
>   the reason and the assertion IDs come from `project` over the embedded
>   catalog, and a load refuses a catalog of another `projection_version`. The
>   effective value is the value of the attribute.
> - **A value that is not known reads as not available.** The typed graph API
>   gives `AttributeValue.extracted` as `None` for an answered attribute whose
>   model holds no extracted value, and `ProjectionRecord.status` as `None` for
>   a graph with no record of the projections.
> - **A load checks the record** against the embedded catalog and the embedded
>   model (`validation._projection_issues` and
>   `validation._extracted_value_issues`). It cannot check an extracted value,
>   a refusal of the gate or its codes, because the Report holds each one only
>   once.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123), section
> 5 of its [design](https://github.com/mstarks01/katra/issues/3123#issuecomment-8168635494),
> on 2026-12-29.** No store holds a **Candidate**. A reader computes it again from
> the stored model and the stored catalog, so the record names the rules that it
> needs:
>
> - `AssertionRecord.scope_rule_version` is the version of the rules that join
>   the scopes of the facts (ADR 0034), for each package. The rules read the
>   catalog only, so the version sits on its record.
> - `FrameworkAnalysis.candidate_rules_version` is the version of the Candidate
>   rules of one package. It sits on the block of the package beside
>   `fired_rules`, because a job with no assertion pass fires rules too, and has
>   no assertion record.
> - **A load refuses a record of another version**, as for `projection_version`,
>   because the code holds no older rule. To compute the leads of an older
>   record, use the revision of the code that wrote it. A block with no version
>   loads only where `answered_candidates` and `unresolved_candidates` hold no
>   entry, because the version of its rules is not known ([#3142](https://github.com/mstarks01/katra/issues/3142),
>   item 5). The blocks of the archived Baselines are such blocks, and so is the
>   block of a stub.
> - **The order of the rows and of the subjects of the catalog changes no fact
>   and no open comparison that a Candidate shows**, by the maintainer's ruling
>   of 2026-12-29. `candidates.facts_text` sorts the facts of a text before the
>   cut, and a rule reads the joins of a flow in sorted order, because a lead
>   shows the first open comparisons. A projected attribute keeps the spelling
>   of its first row, so a lead on the attribute shows that spelling. The rules of
>   STRIDE with this order are version 2. No reader of version 1 exists, so a
>   Report with a STRIDE block of version 1 does not load. The web app answers
>   `409` and asks for a new submission, and `/v1` returns the stored report.
> - An Observation is named by its assertion ID and its origin. The groups of a
>   join hold the Observations, so two of them with one assertion ID stay apart.
> - The record states the link from a Claim to a Candidate that a lane agent
>   stated ([ADR 0185](0185-a-lane-agent-states-which-candidates-a-claim-answers.md)).
>   Code computes no link, because it cannot know one.

**A question has a state apart from its fact.** The typed graph API keeps the
state of a question (listed, answered, skipped, "I don't know") apart from the
state of a fact (settled or open). An "I don't know" answer and the
`interface_kind` precondition remove a question from the questions that the
**Question Set** lists, while its fact stays open. Today the answers that the
**Answer State** holds give the state of a question, and no fact record holds "I
don't know".

**A part answer in a job with no catalog projects into no attribute.** In a job
with no assertion catalog, an accepted part answer stays only in the answers
that the **Answer State** holds. It reaches the lanes as its line of the answers
Source, and it projects into no attribute. So such a job can ask a second
question about the same thing: an answer `internet: yes` to `reachability`
leaves `exposure` open in 3 of 3 pairs with no catalog, against 24 of 24 settled
with a catalog (test 24). ADR 0075 runs the assertion pass by default, so a job
with no catalog comes from a deployment that turns the pass off.

### 7. A Claim has one record of facts

For each Claim, code resolves one record of facts: its grounds, and the facts
that it waits on. Each fact keeps the reason that it is in the record: a ground,
a related unknown, or a part that the finding waits on. A reader that needs only
what the finding rests on reads the grounds.

**Today.** `fact_answers.fact_record` gives the record from two inputs.
`Claim.grounds` holds what the Lane Agent cited. `RuledClaim.waits_on` is the
one reader of the critic's `related_unknowns`. An open ground and a fact that
the Claim waits on go through `open_facts.routed`, with the routes of
`open_facts.fact_routes`, to the fact that a question asks. A settled ground
stays as `Claim.grounds` names it. From the record, the follow-up and the reach
of a correction read only the open grounds, and the card reads no ground. The
reach of a correction also reads each ground in `Claim.grounds`.

Claim identity keeps its present projection. A Claim's identity reads its
grounds through `row_controls` and does not change with this rule.

Test 22 measured the record. With both inputs, 21 of 21 questions of one job
share a fact key with a suggested control of the Claim that waits, against 5 of
21 with the grounds alone. Over 52 local Reports with an assertion record, the
share went from 43.6% to 66.7%. The rise comes mostly from the construction: a
Fact Question with the basis `critic` reads `related_unknowns` too.

### 8. The settle rules that exist only in code

This section states each rule in this repository's words, with the function on
`main` that holds it. Test 27 and experiment 32 found that only code holds them.
A second implementation of the settle logic follows these rules, and the typed
graph API states them.

1. **The value that says a control is not there depends on the predicate.** For
   most predicates it is `absent`. For a part of a Question Kind that protects
   on "yes", it is the value that the "no" answer of that part writes: a
   capacity part's `no` says that no limit exists. A part that protects on "no"
   names no control. Function: `assertions.missing_value`, read through
   `states_missing`.
2. **For a part that protects on "yes", only the "yes" value says that the
   control is there.** Another stated value, such as `not applicable`, says
   neither, so it takes no side in a cross conflict. Function:
   `assertions.states_present`.
3. **A conflict inside one group and a cross conflict are two records.** At one
   subject and scope, a disagreement between rows of one predicate and a
   disagreement between the two predicates of a `CROSS_CONFLICTS` pair are each
   reported, each under its own predicate. An answer adjudicates both. Function:
   `assertions.conflicts`, over `_disagreements` and `_cross_conflicts`.
4. **Where an answer can set the value, only the answers state it.** An answer
   that can set the value is valued, admissible and unscoped (`_drives_value`).
   Under one attribute, the rows that state the value are then the answers
   alone, for the projection and for the contradiction check. The other rows
   stay in the catalog as Observations of their facts, and take no part in the
   comparison. Where no such answer exists, each valued row counts. Function:
   `assertions._value_rows`, read by `project` and `contradictions`.
5. **The text of a qualified `unknown`.** An attribute that holds a closed term
   or an Element ID (`exposure`, `trust_zone`) takes the bare `unknown`. A prose
   attribute takes `unknown; `, then the reason of the projection, then each
   admissible row's value with its scope. A control attribute takes an `unknown`
   control with that text as its detail. Code cuts the text at the bound of the
   attribute. Function: `assertions.qualified`, with `QUALIFIED_SPELLING` and
   `_QUALIFIED_BECAUSE`.
6. **Where the model holds a gate issue before any projection, the gate
   refuses each projection.**
   Where the model fails `validate` before any projection, no projection
   applies. Production gives `prepare` only a model that passed the gate, so
   production cannot reach this case. Function:
   `assertions.projection_rejections`, read by `apply_projection`.

Two more conditions of a projection are not in this list. The ADR 0041 guard
(`_unchecked_over_lead`) keeps an unchecked row from a change of a lead into a
control, and ADR 0041 states it. Section 9 states the rule of the gate over
the projections.

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), finding
> G07, on 2026-12-28.** The typed graph API gives each projection a status that
> says what happened to its value. `applied` says that the attribute holds the
> value. `qualified` says that the attribute holds a qualified `unknown`, and
> `guarded` says that the ADR 0041 guard stopped the value. `held-back`,
> `rejected` and `answered` say that the attribute keeps its value. Rule 10 of
> the projection in `katra.graph_api` states the order of the six.

### 9. The gate refuses only the projections that fail

This section answers
[#2918](https://github.com/mstarks01/katra/issues/2918). The validity gate
reads the model with each projection alone written in. A projection fails where
the gate finds an issue there. The projection that fails is not written, and its
attribute keeps what extraction wrote. Each other projection applies, and an
accepted answer applies too. Then the gate reads the model with each projection
that passed. Where it finds an issue there, no projection applies. Section 8, rule 6
holds for a model that fails the gate before any projection. Function:
`assertions.projection_rejections`, read by `apply_projection` and by the typed
graph API, which reports each projection that fails as `rejected` with its gate
codes. A projected `trust_zone` that names an absent zone fails alone, so it
never reaches `boundary_crossings`.

## Considered options

- **Two levels, where the writer never keeps two rows with one assertion ID.**
  Rejected: an answer that agrees with a Source removes the provenance of the
  Source, or writes no answer row, and then an answer to a conflict question has
  no row that adjudicates (ADR 0163).
- **Two levels, with the origin as a part of the assertion ID.** Rejected: a
  citation then names a writer and not a value, each Evidence Reference to an
  answer row changes, and each stored catalog with an answer row re-keys.
- **An attribute answer supersedes each row behind the attribute.** Rejected:
  this is the present behaviour, and it supersedes rows that can be true beside
  the answer, against the rule of section 5. It removes compatible Observations
  of a Source, also a settled one (40 answers over the corpus, experiment 28).
- **An attribute answer supersedes no row.** Rejected: a row that states the
  opposite of the answer could reach a lane.
- **The narrow rule of an attribute answer for an answer to a row too.**
  Rejected: the person saw the row and answered its place, so the answer
  replaces the row explicitly.
- **Presence against absence only, for an attribute answer.** Rejected: an
  answered trust boundary stays beside a row that names another one.
- **Any different value of a predicate of one value, free text included.**
  Rejected: two spellings of one value give a false conflict.
- **A table of the effect of each attribute and predicate pair.** Rejected: the
  registry already holds the link, and the table states it a second time.
- **A table of the reverse direction of each pair.** Rejected: one list of
  equivalent pairs, with the default "forbidden", holds the same rule with one
  row.
- **A stored record of the origin of an attribute value.** Rejected: code
  already reads the origin from the **Answer State**, the projections and the
  Assumptions.

## Consequences

- No code changes with this ADR. Each change that it asks for lands with the
  typed graph API (ADR 0179) or after it.
- Six consumers move behind the API before a superseded row stays:
  `row_controls`, `fixes.missing_rows`, the source conflicts of
  `early_questions`, `fact_routes`, `fact_writes` and the Candidate rules of
  both packages (experiment 28). The 12 sites that key a mapping by assertion ID
  move or group their rows too.
- A lint checks that each listed equivalent pair shares one set of terms.
- A model that a Report embeds, or a model that is exported alone, holds no
  origin of an attribute value. A Report can show the origin through the API
  when it is built.
- A job with no assertion catalog can ask a second question about the same thing
  after a part answer. A catalog of answer rows for a job whose assertion pass
  is off is a change of storage, and this ADR does not decide it.
- Where two spellings state one value, such as "TLS 1.2" and "TLSv1.2", an
  answer to a row supersedes the row, although the row agrees with the answer.
  The record loses nothing, because the superseded row stays in its list with
  its value.
- For a predicate that holds one value in free text, an attribute answer and a
  row of the Source with another stated value both stay beside each other. The
  maintainer accepts this as the smaller error, because a person sees both in
  the report. The admission check (`control_answer_issue`) refuses a control
  answer that does not say its state, so each control answer reads as `stated`,
  `absent` or `unknown`.
- A person can mean "only mutual TLS". An OAuth row then stays beside the answer
  as an Observation of a Source.
- A second implementation of the settle logic reads section 8, not the code.
  Experiment 32 needed four rounds of corrections to agree with the code without
  it.
- The page text in `docs/Web-App.md` states which rows of the catalog an
  answer supersedes, and that a superseded row stays in the record.
- The step of `SCHEMA_VERSION` to 4.11 carries the list. A stored job of 4.10
  gets `409`, and no reader of the older form stays.
- The step of `SCHEMA_VERSION` to 4.12 carries the extracted values and the
  outcomes of the projections. A stored job of 4.11 gets `409`, and no reader of
  the older form stays.
- The step of `SCHEMA_VERSION` to 4.13 carries the two versions of the rules of
  a Candidate. A stored job of 4.12 gets `409`, and no reader of the older form
  stays.

**The case against, on record.** The removal of rows by an attribute answer is
deliberate. A mark on a row is a state that each reader must respect, and a
reader that misses the mark brings back the fault that the removal prevents.
The separate list answers this case: a reader of the entries cannot see a
superseded row. The corpus
holds no flow where the two authentication predicates meet (0 merges in test
24), so the case of two predicates rests on fixtures.

**What reopens this decision:**

- A predicate whose original value a consumer cannot read through the API.
- A second defect where an answer and a Source row disagree and no reader
  reports it, after #2918 is closed.
- A listed pair whose answer settles a fact that the person did not state.