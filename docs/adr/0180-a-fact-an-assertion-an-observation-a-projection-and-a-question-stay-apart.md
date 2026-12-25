# 180. A fact, an assertion, an observation, a projection and a question stay apart

- **Status**: proposed. Six open points wait for the maintainer's ruling.
- **Date**: 2026-12-25
- **Effort**: [#2921](https://github.com/mstarks01/katra/issues/2921), part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 3
  and 4 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107),
  the [amendment to rule 3](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050956521)
  and the
  [ruling on superseded observations](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053773993).
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  on what its objects and its rule 4 call one assertion;
  [ADR 0046](0046-every-open-fact-is-asked-and-code-writes-the-answer.md),
  where an answer replaces a row and a note says who gave a value; and
  [ADR 0163](0163-an-answer-is-the-adjudication-of-a-conflict.md), where an
  answer removes each row of a `CROSS_CONFLICTS` pair that disagrees with it
- **Relates to**: [ADR 0041](0041-an-unchecked-assertion-informs-and-a-rejected-one-supports-nothing.md),
  whose guard this names as a condition of a projection;
  [ADR 0117](0117-each-question-kind-facet-is-a-predicate.md), whose
  Question Kind is one form of a question; the ADR of
  [#2920](https://github.com/mstarks01/katra/issues/2920), the typed graph
  API, which is the one reader that this decision needs; and
  [#2918](https://github.com/mstarks01/katra/issues/2918), the projected
  model that the gate refuses
- **Evidence**: [test 21](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047311894),
  [test 22](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047142013),
  [test 24](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047656239),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807),
  [experiment 28](https://github.com/mstarks01/katra/issues/2913#issuecomment-8052731775)
  and [experiment 32](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053224100),
  each a comment on #2913. No person signed a measurement.

**How to read this draft.** A sentence that ends with *(open point N)*
depends on point N of the section "Open points". The maintainer rules on each
point, and the sentence is then kept, changed or removed.

## Context

The System Model and the assertion catalog hold one fact in two places: an
attribute of an element, and the rows of the catalog that reach it. Code keeps
the two in agreement on each write path that test 21 ran. Two parts of that
code have no rule in an ADR or in the glossary:

- **What an answer settles.** An answer to the attribute `authentication`
  removes each unscoped row of both predicates that project into it,
  `authentication-mechanism` and `credential-presented`
  (`fact_writes.fact_rows`). Over the corpus, 40 answers remove a row of a
  Source in this way (experiment 28). No table says that an answer to the
  attribute settles each predicate.
- **How a value settles.** Experiment 32 wrote a second implementation of the
  settle logic from the ADRs. It needed rules that exist only in code: the
  value that says a control is not there, the text of a qualified `unknown`,
  and the effect of the gate on the projected model.

Six consumers read a row by the attribute that its predicate projects into,
and so lose the original predicate (experiment 28). Two of them are
`claim_identity.row_controls`, which maps each row to the projected field, and
`open_facts.fact_routes`, which sends each unscoped row to the question of its
attribute.

## Decision

### 1. Four things stay apart

The graph contract keeps a fact, an observation, a projection and a question
apart. Each exists in the code today under another name, so this rule adds no
mechanism.

| Concept | What it is | Where it exists today |
| --- | --- | --- |
| **Fact** | A subject, an original predicate or a field of the System Model, and a scope | The place of a catalog row: its subject, predicate and scope (`assertions.place_identity`, which spells `identity_parts` with the value `unknown`). An attribute of an element. |
| **Observation** | One stated value, with its origin, its support and its assessment. A fact can have several. | One row of the catalog (`assertions.Assertion`, whose `origin` names its writer). The value that extraction wrote to an attribute. |
| **Projection** | Which attribute an observation informs, and under what condition | `Predicate.projects_into` in `REGISTRY`, read through `projected_attribute`; `PROJECTION_EFFECT`; `project` and `apply_projection` |
| **Question** | The group of facts that one answer can settle, with the direction of each effect | A Question Kind and its parts (`QUESTION_KINDS`); an Early Question; a Fact Question; a Link Question. An Early Question and a Fact Question are keyed by an `UnknownKey`. |

A fifth concept, the **assertion**, is one value of a fact. The assertion ID
names it, and one or more observations state it *(open point 1)*. The
assertion ID stays the identity of a citation.

The value that extraction wrote to an attribute is an observation of its own
**field fact**. It is not an observation of a predicate. Where two predicates
project into one field, no rule can choose the predicate that owns the
extracted value, and an observation of both predicates states a value that no
Source stated (experiment 28).

### 2. The key of a fact uses the original predicate

The key of a fact holds the original predicate, never the attribute that the
predicate projects into. Two predicates that project into one attribute are
two facts. Today, only `authentication` has two:
`authentication-mechanism` and `credential-presented`. Each other projected
field has one predicate.

A consumer that groups facts by attribute can still read each original
predicate and each observation behind the group. `assertion_id` and
`place_identity` already hold the predicate. The six consumers that read a row
by its projected attribute move behind the typed graph API (#2920), and the
API gives them the predicate.

### 3. An answer settles another fact only where a written rule says so

The attribute is a way to send an answer to its fact. An answer to one fact
settles another fact only where the two are stated as equivalent, and the
direction of the effect is written down. No code assumes that a projection
runs in reverse, or that one settled part closes its group.

Each attribute question states its group and the effect of its answer on each
predicate fact behind the attribute *(open point 3)*. Each pair of facts
states its reverse direction, or forbids it *(open point 4)*.

Today the tables that state an effect between facts are `projects_into` with
`PROJECTION_EFFECT`, `CROSS_CONFLICTS` and `FIELD_CAPABILITIES`. The removal of
predicate rows by an attribute answer in `fact_rows` has no table.

Test 24 measured the one direction that the writers apply today. An answer
"yes" to the part `internet` of `reachability` settles `exposure` in 24 of 24
cases with a catalog. An answer to `exposure` never settles the part.

### 4. A Claim has one record of facts

For each Claim, code resolves one record of facts: its grounds, and the facts
that it waits on. Each fact keeps its role: a ground, a related unknown, or a
part that the finding waits on. A reader that needs only what the finding
rests on reads the grounds.

The two inputs exist today. `Claim.grounds` holds what the Lane Agent cited.
`RuledClaim.waits_on` is the one reader of the critic's `related_unknowns`.
`open_facts.routed`, with the routes of `open_facts.fact_routes`, sends each
reference to a row to the fact that a question asks.
No code joins them in one record yet.

Claim identity keeps its present projection. A Claim's identity reads its
grounds through `row_controls` and does not change with this rule.

Test 22 measured the record. With both fields, 21 of 21 questions of one job
share a fact key with a suggested control of the Claim that waits, against 5 of
21 with the grounds alone. Over 52 local Reports with an assertion record, the
share went from 43.6% to 66.7%. The rise comes mostly from the construction:
a Fact Question with the basis `critic` reads the same field.

### 5. An answer does not delete an observation of a Source

An answer adds an observation and adjudicates. Where an answer supersedes a row
of a Source, the row stays in the record with its value and a mark that an
answer superseded it. A superseded row settles nothing, and no lane can cite
it.

An answer supersedes a row only where it replaces that row explicitly, or where
the predicate makes the two values incompatible at one scope *(open point 2)*.
An answer that repeats the value of a row of a Source does not supersede it.
The answer and the row are then two observations of one assertion *(open point
1)*.

**When the code changes.** Only together with the typed graph API (#2920),
which is the one reader that skips a superseded row. Before that, nothing
changes on `main`, and the present removal stays.

**Today.** An attribute answer writes the attribute (`fact_writes.answered_model`)
and removes each unscoped row that reaches the attribute (`fact_rows`). An
assertion answer removes each row at its place that is open, is set aside, has
the identity of the answer, or disagrees with it (`fact_writes._settled_by`).
A `superseded-by-answer` issue keeps the ID of each removed row, and not its
value. The removal is deliberate: a row that stays beside an answer can reach
a lane as the opposite fact (tests 19 and 21).

The origin of a field value is a field that code reads *(open point 5)*. Today
only the prose of an element's note says that a submitter gave a value
(`answered_model`).

"The question leaves the list" and "the fact is settled" are two states. An
"I don't know" answer and the `interface_kind` precondition remove a question
from the list while its fact stays open *(open point 6)*.

### 6. The settle rules that exist only in code

Each rule below is stated here in this repository's words, with the function
on `main` that holds it. A second implementation of the settle logic follows
these rules, and the typed graph API states them.

1. **The value that says a control is not there depends on the predicate.**
   For most predicates it is `absent`. For a part of a Question Kind that
   protects on "yes", it is the value that the "no" answer of that part
   writes: a capacity part's `no` says that no limit exists. A part that
   protects on "no" names no control. Function:
   `assertions.missing_value`, read through `states_missing`.
2. **For a part that protects on "yes", only the "yes" value says that the
   control is there.** Another stated value, such as `not applicable`, says
   neither, so it takes no side in a cross conflict. Function:
   `assertions.states_present`.
3. **A conflict inside one group and a cross conflict are two records.** At
   one subject and scope, a disagreement between rows of one predicate and a
   disagreement between the two predicates of a `CROSS_CONFLICTS` pair are each
   reported, each under its own predicate. An answer adjudicates both.
   Function: `assertions.conflicts`, over `_disagreements` and
   `_cross_conflicts`.
4. **Where an answer can set the value, only the answers state it.** An answer
   that can set the value is valued, admissible and unscoped
   (`_drives_value`). Under one attribute, the rows that state the value are
   then the answers alone, for the projection and for the contradiction check.
   The other rows stay in the catalog as the facts that they state, and take no
   part in the comparison. Where no such answer exists, each valued row counts.
   Function: `assertions._value_rows`, read by `project` and `contradictions`.
5. **The text of a qualified `unknown`.** A field that holds a closed term or
   an Element ID (`exposure`, `trust_zone`) takes the bare `unknown`. A prose
   field takes `unknown; `, then the reason of the projection, then each
   admissible row's value with its scope. A control field takes an `unknown`
   control with that text as its detail. The text is cut at the bound of the
   field. Function: `assertions.qualified`, with `QUALIFIED_SPELLING` and
   `_QUALIFIED_BECAUSE`.
6. **A gate issue that exists before a projection discards the projection
   too.** `apply_projection` puts the projected model through `validate`, and
   any issue discards each projection, also an issue that the model held
   before the projection. Production gives `prepare` only a model that passed
   the gate, so production cannot reach this case. Function:
   `assertions.apply_projection`.

Two more conditions of a projection are not in this list. The ADR 0041 guard
(`_unchecked_over_lead`) keeps an unchecked row from a change of a lead into a
control, and ADR 0041 states it. The discard of each projection where the gate
refuses the projected model (`apply_projection`) exists only in code, and
section 7 leaves it open.

### 7. A projected model that the gate refuses: not decided here

Where the projected model fails the gate, `apply_projection` returns the model
that extraction wrote and applies no projection, accepted answers included.
What the service must do instead is not decided here. It is the open question
of [#2918](https://github.com/mstarks01/katra/issues/2918). The rule of this
ADR does not depend on its answer.

## Open points

Each point is a question for the maintainer. This draft chooses none of them.
Each recommendation is a proposal.

### Open point 1: two levels or three

**The question.** Does the contract name three levels (a fact; an assertion,
which is one value of a fact that the assertion ID names; and an observation,
which is one origin with its support and assessment), in place of two?

**The collision that makes the point necessary.** `assertion_id` computes the
ID from the predicate, the subject, the scope and the canonical value. The
origin is not a part. So an answer row and a row of a Source that state one
value have one ID. Text values fold before the digest, so `mTLS` and `mtls`
are one value. The ruling of section 5 keeps the row of the Source. Then:

1. The answer row and the kept row reach `AssertionRecord.over`, which calls
   `catalog_issues`.
2. `catalog_issues` calls `_identity_issues`, which reports
   `duplicate-assertion` for the second row, with the message "two rows share
   one identity; one row carries both spans".
3. `quarantine` removes each row whose ID a refusal names. Both rows have that
   ID, so both rows leave the catalog, and **the answer is lost too**.

A probe on `main` at `ea889af89` confirmed steps 2 and 3: one row of
`authentication-mechanism` with the value `mTLS` from a Source, and one answer
row with `mtls`, gave one ID, one `duplicate-assertion` issue, and an empty
catalog after `quarantine`.

The state is common, not an edge. An answer to a conflict question usually
picks the value of one Source, so its row has the ID of that Source's row.
Today `_settled_by` removes the row of that Source ("the answer's own
identity"), so the gate never sees two rows. Test 21 found that no production
path reaches two rows with one ID, and
[experiment A2](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046413637)
found that the readers depend on row order where two rows have one ID. The
[answer to the final review](https://github.com/mstarks01/katra/issues/2913#issuecomment-8054321508)
names the consequence.

**The glossary today.** The entry "Assertion" says that the identity makes two
Sources for one fact one Assertion with two spans. That holds where the two
rows have one writer: the resolver merges the spans into one row. It does not
hold for two writers, because the `Assertion` model refuses an answer row with
a span of another Source, and a row of a Source with a span of the answers
Source.

**Options.**

- **(a) Three levels.** A fact; an assertion, which the ID names; an
  observation, which is one row with one origin. The stored rows keep their
  shape. The gate refuses two rows with one ID and one origin, and admits an
  answer row beside a row of a Source with the same ID. The typed graph API
  gives an assertion with each observation behind it.
- **(b) Two levels, and the ID names the observation.** The writer never keeps
  two rows with one ID. An answer that repeats the value of a row of a Source
  removes that row, as `_settled_by` does today, or writes no answer row.
- **(c) Two levels, and the origin is a part of the ID.** An answer row and a
  row of a Source then have two IDs.

**Cost of each option.**

- (a): The gate check `duplicate-assertion` changes its key. 12 sites in 6
  modules build a mapping keyed by assertion ID (`assertions`, `evidence`,
  `fact_answers`, `fact_writes`, `open_facts`, `report_marks`), and each one
  keeps one row of two. For example, `_projected_model` reads each row of a
  projection from such a mapping. Each site must move behind the API, or
  group the rows, before a superseded row stays. The glossary gains two
  entries.
- (b): No change of the gate. The provenance of the Source is lost where an
  answer agrees with it, which is the case that the final review asks to keep.
  Where the writer writes no answer row, an answer to a conflict question has
  no row, and `_drives_value` has nothing to read, so the adjudication of ADR
  0163 fails.
- (c): A change of the identity rule. Each Evidence Reference to an answer row
  changes, each stored catalog that holds an answer row re-keys, and the
  replay over `evals/emissions/` must run. A citation then names a writer, not
  a value, so two Lane Agents that cite one value cite two IDs.

**What the glossary must change.**

- (a): "Assertion" becomes one value of one fact, which its ID names. A row
  becomes an Observation of it. Two Sources with one value stay one row with
  two spans, and an answer with that value is a second Observation of the same
  Assertion. New entries: Fact and Observation.
- (b): "Assertion" keeps its meaning, and it is the observation of rule 3.
  "Observation" is not a glossary term, because one word has one meaning. The
  entry adds that an answer with the value of a row of a Source replaces that
  row. New entry: Fact.
- (c): "Assertion" keeps its meaning, and its identity sentence adds the
  origin. The sentence "two sources for one fact are one Assertion with two
  spans" stays true only for two Sources of one writer. New entry: Fact.

**The case against (a).** The corpus never reached the state (test 21). The
shape of the stored rows does not change, so each reader that bypasses the API
sees two rows with one ID. 51 modules read the records directly today
(experiment 32). One more glossary term adds to four that rule 3 adds.

**Recommendation: (a).** The ruling of section 5 keeps the row of a Source,
and only (a) keeps both that row and the answer without a loss of either.

### Open point 2: when an answer supersedes

**The question.** Does an answer supersede an observation only where it
replaces it explicitly, or where the predicate makes the two values
incompatible at one scope?

**Options.**

- **(a) Explicit or incompatible.** An answer to a row supersedes that row. An
  answer supersedes another row only where the two disagree under the rule of
  `assertions.disagree`: one value of a predicate of one value, or a control
  that is there against one that is not. A compatible row stays and settles.
- **(b) Today's rule.** An attribute answer supersedes each unscoped row of
  each predicate that reaches the attribute (`fact_rows`).

**Evidence.** Experiment 28: an answer to `authentication` removes the rows of
both predicates, also a settled row of a Source, and both predicate facts
become unstated with no question to ask them again. 40 answers over the corpus
do this. `authentication-mechanism` and `credential-presented` both have the
multiplicity "many" in `REGISTRY`, so mutual TLS can stand beside OAuth. In the
corpus, 0 of 278 attribute values rest on more than one predicate
(experiment 28).

**Cost.** (a): the writer needs a rule for the incompatibility of a field
answer with a predicate row, which depends on open point 4. (b): no cost now;
the over-closure stays.

**The case against (a).** The attribute question asks how a flow
authenticates, which a person can read as the whole answer. An answer
"mutual TLS" can mean "only mutual TLS", and an OAuth row that stays beside it
is then the opposite fact that tests 19 and 21 found.

**Recommendation: (a).** A row that disagrees is still superseded, so the
fault of tests 19 and 21 does not come back. A row that can hold beside the
answer is a fact of a Source, and the ruling keeps it.

### Open point 3: the group of an attribute question

**The question.** How does an attribute question state its group, and the
effect of its answer on each predicate fact behind the attribute?

**Options.**

- **(a) A table** keyed by field and predicate, with one effect for each pair.
  A test checks the table against `projects_into`.
- **(b) Derived.** The group is each predicate that projects into the field,
  read from `projects_into`, and each has the one effect of open point 2.
- **(c) Today.** The rule stays in the body of `fact_rows` alone.

**Evidence.** Experiment 28: only `fact_rows` holds this rule. Test 24: each of
126 early authentication questions holds two fact keys, so a question is a
group of keys, and the question does not split. Of the six projected fields,
only `authentication` has two predicates.

**Cost.** (a): a table of seven rows and a test. (b): no new table; the effect
cannot differ for each predicate. (c): no cost; a second implementation must
copy the body of `fact_rows`.

**The case against (b).** A uniform effect cannot say that an answer to
`exposure` settles `internet-exposure` and that an answer to `authentication`
settles neither predicate.

**Recommendation: (b), and (a) where open point 4 lists an equivalence.** Code
derives the group from the registry, and a table holds only the judgement that
the registry cannot hold.

### Open point 4: the reverse direction of a pair

**The question.** Does each pair of facts state its reverse direction, or
forbid it?

**Options.**

- **(a) A table of each pair**, with the forward effect, and the reverse effect
  or "forbidden".
- **(b) Forbidden unless listed.** The forward direction of a projection holds.
  The reverse holds only for a pair that a short list states as equivalent.
- **(c) Today.** The reverse effects stay in the writers.

**Evidence.** Experiment 28: an answer to `exposure` removes the
`internet-exposure` rows of a Source in 5 of 27 cases, and with scoped rows it
writes a new unscoped `internet-exposure` answer row. No table states this
direction. `exposure` and `internet-exposure` share one set of terms and can be
equivalent. `authentication` and its two predicates cannot. Test 24: the
reverse never settles the part `internet`.

**Cost.** (a): a row for each projection, each `CROSS_CONFLICTS` pair and each
equivalence of a part. (b): a list of one pair today
(`exposure` with `internet-exposure`). (c): no cost; the five removals stay
with no rule.

**The case against (b).** The list starts with one pair, and a pair that
someone omits is forbidden with no warning. Under (a), a table with no row
for a pair fails a test.

**Recommendation: (b).** No code assumes that a projection runs in reverse,
which is what rule 3 asks. One listed pair holds today's effect where it is
sound.

### Open point 5: the origin of a field value

**The question.** Where does the origin of a field value live, so that code
reads it?

**Options.**

- **(a) A field on the System Model**, beside each attribute value or in a
  list beside the Assumptions.
- **(b) Derived by the API** from the records that hold it today: the Answer
  Set through `AnswerState.fact_origin` (the one reader of the rung of an
  answer, ADR 0125), the projections that `apply_projection` applied, and the
  Assumptions.
- **(c) Today.** The note of the element says it in prose.

**Evidence.** Experiment 28: the System Model holds no field for the origin, so
the view read the Answer Set. Test 24: after an attribute answer, a fact record
holds the value with the origin `extraction`.

**Cost.** (a): a change of the stored System Model, which ADR 0095 and
`RECORD_FIELDS` decide on. (b): no stored change; a reader of the model alone,
such as an exported model, does not see the origin. (c): no cost; the
provenance rule of `AGENTS.md` stays broken.

**The case against (b).** The model that a Report embeds holds a value of an
answer with no mark, and the note stays a second record of the origin that no
code reads.

**Recommendation: (b).** Code already holds the origin in a field that it
reads. A second stored copy is a second reader of one rule.

### Open point 6: a question that leaves the list, and a part answer with no catalog

**The question.** Is "the question leaves the list" a state apart from "the
fact is settled", and where does an accepted part answer live in a job with no
assertion catalog?

**Options for the first half.**

- **(a) Two states in the API.** A question state (listed, answered, skipped,
  "I don't know", held back by a precondition) and a fact state (settled,
  disputed, open, unstated).
- **(b) Today.** The Answer Set holds the question state, and no fact record
  holds "I don't know".

**Options for the second half.**

- **(c) The Answer Set only.** In a job with no catalog, a part answer reaches
  the lanes as its line of the answers Source and projects into no attribute.
  The rule says so.
- **(d) An observation from the Answer Set.** The API reads the part answer as
  an observation and projects it, with no catalog row.
- **(e) A catalog of answer rows** in each job, also where the assertion pass
  is off.

**Evidence.** Experiment 28: with no catalog, an answer `internet: yes` writes
no row and `exposure` stays open, in 3 of 3 pairs. Test 24: 24 of 24 with a
catalog, 0 of 3 without. Test 21: "I don't know" leaves both copies open, and
the question is not asked again, in 25 of 25 runs. ADR 0075 runs the assertion
pass by default, so a job with no catalog comes from a deployment that turns
it off.

**Cost.** (a): two state fields in the API, and no stored change. (c): no
change of behaviour; the `exposure` question stays open after the answer.
(d): the Candidate output of a job with no catalog changes. (e): a deployment
with the pass off gets catalog rows, against what ADR 0075 and ADR 0163 say
for that deployment.

**The case against (c).** The person answers the part, and the report can ask
`exposure` again in the same job.

**Recommendation: (a) and (c).** "I don't know" is a state of the question,
and the API holds it there. A deployment that turns off the pass turns off the
place of a fact, and the rule says so.

## Consequences

- No code changes with this ADR. Each change that it asks for lands with the
  typed graph API (#2920) or after it.
- Six consumers move behind the API before a superseded row stays:
  `row_controls`, `fixes.missing_rows`, the source conflicts of
  `early_questions`, `fact_routes`, `fact_writes` and the Candidate rules of
  both packages (experiment 28).
- A second implementation of the settle logic reads section 6, not the code.
  Experiment 32 needed four rounds of corrections to agree with the code
  without it.
- The glossary holds Fact, Observation, Projection and Question, and the entry
  "Assertion" follows open point 1.
- The page text in `docs/Web-App.md` says that an answer removes catalog facts.
  It changes with the code, not with this ADR.

**The case against, on record.** The removal of rows by an attribute answer
is deliberate, and a mark is a state that each reader must respect. A reader
that misses the mark brings back the fault that the removal prevents. The
corpus holds no flow where the two authentication predicates meet (0 merges in
test 24), so the case of two predicates rests on fixtures.

**What reopens this decision:**

- A predicate whose original value a consumer cannot read through the API.
- A second defect where an answer and a Source row disagree and no reader
  reports it, after #2918 is closed.
