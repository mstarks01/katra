# 34. An assertion is a scoped statement with a support span, and an element attribute is its projection

- **Status**: accepted
- **Date**: 2026-09-14
- **Effort**: Phase 1 of
  [#926 — implement a source-backed assertion layer](https://github.com/mstarks01/katra/issues/926),
  which elaborates [#741](https://github.com/mstarks01/katra/issues/741) and
  answers the root-cause audit in
  [#925](https://github.com/mstarks01/katra/issues/925).
- **Evidence**:
  [`docs/research/assertion-readers.md`](../research/assertion-readers.md), the
  reader inventory and the corpus measurement this decision rests on.
- **Relates to**:
  [ADR 0010](0010-package-cannot-extend-the-evidence-catalog.md), whose three
  tests every widening of what an agent may read must pass;
  [ADR 0031](0031-a-claim-identity-carries-no-direction.md), whose computed,
  versioned identity this copies; and
  [ADR 0032](0032-a-derived-crossing-names-an-inferred-zone.md), whose
  derived-never-declared rule this copies.
- **Amended by**: [ADR 0041](0041-an-unchecked-assertion-informs-and-a-rejected-one-supports-nothing.md),
  under which an unchecked assertion informs and a rejected one supports
  nothing (projection version 5);
  [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  under which a new consumer reads the typed graph API and not the catalog or
  the element attributes;
  [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  under which an assertion is one value of a fact that one or more
  observations state;
  [ADR 0181](0181-a-relationship-is-the-row-that-states-it-and-a-mention-keeps-its-wording.md),
  under which a relationship has its own computed ID beside the assertion ID,
  and a resolution is a record beside the row; and
  [#3091](https://github.com/mstarks01/katra/issues/3091), by the maintainer's
  ruling of 2026-12-28, under which only an environment rejects a join of facts
- **Amended by**: [#3123](https://github.com/mstarks01/katra/issues/3123),
  sections 1 and 6 of its design, under which a chain of facts has one of three
  states by its scopes, and a rule joins facts only with `join_scopes`;
  and the maintainer's ruling of 2026-12-29, under which a conditional lead
  tells the lane agent in one sentence that the sources do not settle its facts
- **Amended by**: [#3142](https://github.com/mstarks01/katra/issues/3142), item 3,
  under which a join takes settled facts only, and item 4, by the maintainer's
  ruling of 2026-12-30, under which only two known environments reject a join
- **Amended by**: [ADR 0036](0036-a-settled-assertion-is-evidence-a-lane-may-cite.md), which
  settles the first consumer of the assertions
- **Amended by**: the implementation audit of
  [#926](https://github.com/mstarks01/katra/issues/926), under which the
  projection writes a qualified `unknown` where the rows settle no one value
  (projection version 3)

## Context

The **System Model** holds one string per security-relevant attribute. That
string is the only record of what a **Source** stated about a control, and every
rule reads its leading token.

**The corpus already writes more than one fact into one string.** Across the 13
blessed models, extraction states 21 mechanism values. Twelve join two clauses.
**Ten state an absence, and the Evidence Catalog offers nothing for any of the
ten** — `control_state` reads them as `stated`, so no entry is published, no
candidate rule fires, and no figure moves. The facts inside them are of four
kinds the schema has no field for: a second control's absence, a credential's
sharing scope, a credential's lifecycle, and an authorization grant.

**The gap is measurable from both ends.** `tests/test_evals_modes.py::TestWhatNoFigureHereReaches`
pins three mutations that every extraction figure scores as perfect: reverse
`no MFA` into `MFA enforced for every shopper`, replace every excerpt with a real
quote about something else, or move one flow's controls onto another flow.
#927 closed the empty-citation hole and #928 published the comparison
denominator. Neither reaches these three, because each needs a judgement about
what a source *means*, and no reduction of a string to a state supplies one.

**The seam is narrower than it looks.** The reader inventory finds 15 production
readers of the migrated facts. Eleven route on `control_state`, and two more
route on the same leading-token read. One renders the value verbatim into the
prompt every lane agent and every critic reads.

## Decision

**Extraction emits an assertion catalog beside the graph. The graph stays
authoritative for topology. For a migrated predicate the catalog becomes
authoritative, and the element attribute becomes a projection code computes.**

This ADR freezes the contract. It ships no schema; `#926` Phase 2 does that.

### The objects

**Assertion** — one statement about one **Subject**, in one **Predicate**, at one
**Scope**. It carries a value, a basis, its support, and a support assessment.
An assertion says what a source states. It never says what the deployed system
does.

**Subject** — what an assertion is about. Six types. `component`, `interaction`
and `zone` bind to an **Element ID** the graph already carries. `principal`,
`credential` and `artifact` are the assertion layer's own, so a shopper account
class needs no invented Process to hold a fact about it. A subject carries a
stable ID, a display label and its aliases, and the label is never the ID.

**Scope** — an ordered tuple of typed qualifiers that says who or what the
assertion covers. Five kinds: `principal`, `operation`, `resource`,
`environment`, `condition`. An empty scope means the source stated the fact
without a qualifier. It never means "every principal".

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123), section
> 1 of its [design](https://github.com/mstarks01/katra/issues/3123#issuecomment-8168635494),
> on 2026-12-29, over the maintainer's ruling of 2026-12-28 on
> [#3091](https://github.com/mstarks01/katra/issues/3091).** A rule that joins
> facts reads their scopes as a whole chain, with one fact of each step. The
> chain has one of three states:
>
> | Qualifiers of one kind in the chain | `environment` | The other four kinds |
> |---|---|---|
> | No fact names the kind | no effect | no effect |
> | Each fact names it, and all share a value | compatible | compatible |
> | Some facts name it and share a value, and others do not name it | indeterminate | indeterminate |
> | The facts that name it share no value | **incompatible** where the facts that name only known environments share none, else indeterminate | indeterminate |
>
> - The strongest kind decides the chain: an incompatible kind first, then an
>   indeterminate one. Three facts can share a value in each pair and share none
>   together, so the rule reads the chain.
> - **Only an environment rejects a join**, by the ruling of 2026-12-28, **and
>   only where two known environments differ**, by the maintainer's ruling of
>   2026-12-30 on [#3142](https://github.com/mstarks01/katra/issues/3142), item 4:
>   "Reject only names that we know are different. A short fixed list holds them:
>   production, staging, development and test. Give a conditional lead for each
>   other difference, such as "prod" and "production", or "eu-1" and "blue"."
>   This replaces the part of the ruling of 2026-12-28 under which each two
>   different names of an environment reject a join.
> - An environment is free text, folded as the scope key folds it. The list holds
>   no alias, so `prod` and `production` are neither one environment nor two that
>   exclude each other: the comparison is open.
> - A fact holds at each environment that it names. So it is limited to known
>   environments only where each name of it is on the list. A chain is
>   incompatible where the facts with such a limit share no environment.
>
>   | Two facts name | The chain |
>   |---|---|
>   | two different known environments | incompatible |
>   | a known environment and another name | indeterminate, `different-values` |
>   | two different names that are not known | indeterminate, `different-values` |
>   | a known environment with another name, and a different known one | indeterminate, `different-values` |
>   | one name twice, known or not | compatible |
>   | an environment, and none | indeterminate, `scope-on-some-facts` |
>
> - The maintainer accepted three costs of the ruling of 2026-12-30. A report
>   whose assertion record has scope rule version 1 does not load. A system with
>   its own names of environments gets more conditional leads. The list needs
>   upkeep.
> - The values of the other four kinds are free text too, and no field says that
>   two of them exclude each other: "tenant A" and "administrators" can be one
>   principal. So the chain is indeterminate, and the lead stays as a
>   conditional one that says what is not settled.
> - **"This holds everywhere" and a fact with no scope are two cases.** The
>   record holds only the second one, and a missing scope never proves the first
>   one. A chain where no fact names a scope is compatible, because its facts
>   have one scope. A chain where only some facts name a scope is indeterminate.
> - A fact that names more than one value of a kind holds at each of them.
>
> `katra.scopes.QUALIFIER_EXCLUDES` holds the values of each kind that exclude
> each other, and `katra.scopes.KnownEnvironment` is the list of the environments.
> `katra.scopes.join_scopes` gives the chains of a join as groups, with the facts
> that work together. A **Candidate** shows the result in `scope_evidence` and
> `scope_open`.
>
> **A conditional lead tells the lane agent in one sentence that the sources do
> not settle if its facts apply together**, by the maintainer's ruling of
> 2026-12-29. The question of a rule rides once beside the leads of a lane, and
> it states the facts of each lead as settled. So `candidates.as_lanes_read`
> writes `CONDITIONAL_SCOPES` into the `scope_note` of each conditional lead of
> a lane input, and the report shows the same words. Each other lead and each
> question keep their exact text. A rule gives no note, so the note moves no
> digest of the leads and no `candidate_rules_version`. No live run measured the
> effect on the output of a lane.
>
> **A rule of a Framework Package joins facts only with `join_scopes`**, by
> section 6 of the same design. The `mypy` plugin
> `tests/record_boundary_plugin.py` holds this in `katra.frameworks`, with the
> error code `scope-boundary`:
>
> - No code reads the attributes `scope` and `scope_key` of a fact, or a private
>   name of `AcrossScopes`, `SettledFacts` or `ScopedStep`.
> - No code reads a member of `UNSCOPED_MEMBERS`, such as
>   `SystemGraph.observations` or `SystemGraph.relationships`. Each one gives
>   facts of every scope, and not as an `AcrossScopes`.
> - Only a definition of `JOIN_SITES` or of `EACH_SCOPE_SITES` holds an
>   expression that gives an `AcrossScopes`, a `SettledFacts`, a `ScopedStep`, or
>   what a join of them gives. So a rule cannot join two facts by the truth
>   values of two lookups, or by the keys of `by_value`.
> - Each site holds the count of lookups that its table gives. A site of
>   `EACH_SCOPE_SITES` holds one, because it reads one fact and joins nothing.
>   Only such a site calls `each_scope`.
>
> The plugin does not see how a listed site combines its facts, and its
> docstring names the other shapes that it does not see. `JOINS` of
> `tests/test_rule_joins.py` holds the chains of each join, and the test runs
> each one with compatible, indeterminate and incompatible scopes. A call of
> `join_scopes` with no row there fails.
>
> **A join takes settled facts only**, by item 3 of
> [#3142](https://github.com/mstarks01/katra/issues/3142), on 2026-12-30. A step
> of `join_scopes` is a `SettledFacts` or a `ScopedStep` of one, and
> `AcrossScopes.settled` and `AcrossScopes.holding` give the `SettledFacts` of a
> lookup. `mypy` refuses the `AcrossScopes` itself as a step, and a run fails on
> it. So a disputed or an open fact supports no chain. The leads of the present
> rules and `SCOPE_RULE_VERSION` do not change, because each rule joined only
> settled facts before this change. `chain_state` compares the scopes of any
> facts, settled or not, for an inspection.

**Support Span** — where a statement sits in a source. It carries the source
label, the source's content digest, the exact quote, and Unicode code-point
offsets into the retained original text. A discontiguous excerpt takes several
spans.

**Predicate registry** — a table that defines each predicate: its meaning, the
subject types it accepts, its value type, whether it requires a scope, its
multiplicity, and the graph field it projects into.

### Ten rules

**1. An unknown is an assertion, not a missing row.** Every predicate admits two
terms beside its own vocabulary: `absent` and `unknown`. An `unknown` carries a
reason — `silent`, `hedged`, `unmeasured` or `truncated` — and needs no support
span. So a bound that stops the work writes a row rather than dropping a fact,
and #926's coverage object needs no separate type. **Absence from the catalog is
never an absent control.** It is a predicate nobody asked about.

**2. An absence is a positive statement, and its basis says who made it.** A
value of `absent` with basis `stated` is the source saying *no*. The same value
with basis `inferred` is this service saying so. The two never collapse.

**3. A conflict is derived, never declared.** Two assertions that share a
subject, a predicate and a scope, and differ in value, *are* the conflict. One
reader computes the set from the catalog. Nothing stores a conflict record,
because a stored record and the rows behind it are two readers of one rule. No
source order and no arrival order settles a conflict: **Source** already makes
no authority claim, and this changes nothing about that.

**4. Identity is computed, versioned, and local to one artifact.** An
assertion's ID is a pure function of its subject, its predicate, its scope and
its canonical value. A reader recomputes it rather than trusting a stored hash,
exactly as a **Claim** identity recomputes, so improving the rule re-keys the
catalog by recomputation. Two assertions that agree on all four are one
assertion with two support spans, which is how two sources for one fact keep
both provenances. **The ID is not a cross-run alignment.** Two extraction runs
that word one mechanism differently produce two IDs, and matching them is an
explicit alignment step whose unresolved cases stay visible.

**5. Code locates a span. A model never states an offset.** Extraction proposes
a quote. `katra.grounding` decides whether the quote is in the source,
and code records the offsets of the span it found. That keeps one reader for
"is this quote in this source", so a span and a **Ground** can never disagree
about the same quote. A quote that does not verify yields no span, and the
assertion is refused or routed to repair rather than given a fabricated one.

**6. A basis names what is required.** `stated` requires at least one support
span. `inferred` requires at least one premise assertion and an explanation.
`derived` requires a rule ID and its version. `legacy` requires neither and is
never support for anything: an attribute imported from an old report is
`legacy`, whatever quote its element carries.

**7. The extractor's own word is not an assessment.** Support assessment is a
separate field with four values — `unchecked`, `supported`, `unsupported`,
`unresolved` — and it defaults to `unchecked`. Only a reader that is measured
against independent labels may set it, and it records that reader's identity and
version. There is no model judge here, exactly as there is none in claim
identity.

**8. The registry is the service's, and a framework package cannot extend it.**
ADR 0010's three tests hold. A predicate is a fact about the submitted sources
rather than about any method, so every lane of every framework receives the same
catalog. A framework-specific predicate is a framework conclusion wearing a
predicate's clothes, and it is refused.

**9. A projection that cannot fit says `unknown`.** An element attribute is
built from the catalog. Where several scopes or an unresolved conflict cannot
fit one string, the projection writes `unknown` and the catalog keeps every
assertion. It never picks one. A projection never writes a value the catalog
does not hold.

**10. A registry version and a projection version ride in provenance.** Both go
into the artifact's version record, so a run says which registry ruled its
values. A changed source digest, a changed value or a changed scope invalidates
the affected support assessments.

### The first registry

Fourteen predicates. The first release covers authentication, authorization,
encryption and trust relationships, plus the credential and verification
distinctions the audit fixtures need.

| Predicate | Subject | Value | Projects into |
| --- | --- | --- | --- |
| `authentication-mechanism` | interaction, component | mechanism text | `DataFlow.authentication` |
| `credential-presented` | interaction, principal | credential reference or text | `DataFlow.authentication` |
| `mfa-requirement` | interaction, principal | `required` | none |
| `authorization-grant` | principal | operation set; scope requires a resource and an operation | none |
| `credential-sharing` | credential | `per-principal`, `shared` | none |
| `credential-rotation` | credential | `rotated`, `not-rotated` | none |
| `credential-expiry` | credential | `expires`, `does-not-expire` | none |
| `transport-encryption` | interaction | mechanism text | `DataFlow.encryption_in_transit` |
| `storage-encryption` | component | mechanism text | `DataStore.encryption_at_rest` |
| `signature-verification` | artifact, interaction | `verified` | none |
| `destination-verification` | interaction | `verified` | none |
| `network-membership` | component | zone reference | `ZonedElement.trust_zone` |
| `administrative-authority` | principal | component reference | none |
| `tenant-ownership` | component | principal reference | none |

Every predicate also admits `absent` and `unknown`, by rule 1. Nine project into
nothing, which is the measurement in one line: **the graph has no field for nine
of the fourteen facts the first release scopes.**

**Neither zone predicate projects, and `TrustBoundary.kind` is why.** The zone
kind answers who controls a zone and then what authority it holds, so the two
predicates decide it together. It also holds one value from a closed vocabulary
with no `unknown` in it, and rule 9 needs an `unknown` to write when a
projection cannot fit. So the zone kind stays the graph's own, and Phase 4 rules
on it with the projection in front of it.

### Registry version 2

The first live run of the assertion node, on `01-payments-checkout`, read two
facts out of one source that the table above has nowhere to put. *"The password
comes from an environment variable on the worker"* is where a credential is
kept, and *"it is the only thing we expose to the internet"* is a claim about
every other component as well as that one. Version 2 answers both.

- **`credential-custody`** — where a credential is kept. Subject `credential`,
  free text, no graph field.
- **`internet-exposure`** — whether a component can be reached from the
  internet. Subject `component`, the terms `internet-facing` and `internal`,
  projecting into `exposure`.
- **`exclusive`**, a field on an assertion rather than a predicate. It says the
  source states **no other subject** holds this predicate at this value, which
  is what lets a reader close the world for one predicate. It is a claim, so the
  gate refuses it on a row that is not `stated` or carries no span.

Sixteen predicates now, **ten of which project into no graph field**.

### Registry version 3

**`represented-by`** — which element of the model stands for a principal, where
the sources say the two are the same thing. Subject `principal`, a component
reference, no graph field, and it could have none: it says which element a
subject *is*, and no element has an attribute for that.

It exists because a rule reads elements and nothing else, so a fact about a
class of accounts reached no rule at all. Measured over the archived assertion
sweeps, 15 of 18 `mfa-requirement` rows sat on a principal and 3 on a flow.

**It is the one predicate whose basis the gate constrains.** `stated_only`
refuses an `inferred` value, so an identification has to come from the sources
and carries a span the gate verifies against the source text. The reason is the
blast radius rather than the confidence: a wrong description is a weak fact a
reader weighs by its basis, while a wrong identification moves every fact about
the subject onto the wrong element with nothing to show that it moved.

Seventeen predicates now, **eleven of which project into no graph field**.

**A fact outside the registry stays source material.** Extraction does not
invent a predicate and does not force a fact into the nearest wrong one. That is
the same rule the asset vocabulary and the **Ground** kinds already follow.

### What this decision does not settle

- **The extraction prompt.** Phase 3 decides how a model is asked for subjects,
  scopes and spans, and whether one call emits topology and assertions together.
- **The consumer migration.** Phase 4 decides how the evidence catalog carries a
  positive assertion, and ADR 0010's three tests govern it.

  **Settled, for the projecting predicates.** The projection is written into the
  element attribute where its reason is `stated` or `absent`, and nowhere else.
  Every other reason is the projection declining, and writing that `unknown`
  into the graph erases what extraction wrote and puts nothing in its place.
  Measured over every archived assertion sweep: 210 settled projections already
  agreed with the blessed model, **7 disagreed and every one of the 7 was the
  catalog reading a stated absence where the graph read `unknown`**, and
  applying the declining ones as well would have erased **55** stated
  attributes. So the catalog is authoritative where it answers, the graph keeps
  its own value where the catalog declines, and the rows stay visible either
  way. The projected model is put back on the session's valid-model key, so the
  model a lane agent reads, the model the report embeds and the model a ground
  resolves against are one value. It runs only where the assertion pass ran.

  **Amended by #926's implementation audit (projection version 3).** "The
  graph keeps its own value where the catalog declines" was two cases with one
  answer. Where the catalog has nothing to add — every row reads `unknown`,
  every row is `legacy`, or several values all hold (`compatible`) — the
  attribute stands. Where its rows say the attribute is *not settled in one
  value* — a conflict, a value stated only for a scope, a row a reviewer set
  aside — the old attribute stood as a definite control over rows that say it
  is not one, and no uncertainty evidence appeared. Those now write a
  qualified `unknown` naming what the rows state, so the attribute reads as a
  question and the rows stay citable (`PROJECTION_EFFECT`). The 55 erasures
  measured above were attributes extracted independently of the catalog;
  against the blessed models of the 103 archived assertion records, no
  projection qualifies, and the two that would have declined as
  `several-predicates` are `compatible` and keep their value. `legacy` rows no
  longer project as `stated`: `admissible` is the one eligibility rule for the
  projection and for `settled`. A row the gate refuses is quarantined from the
  catalog before any reader sees it, including a row whose source text moved
  under its span.

  **Projection version 4 separates a hedge from silence.** Rows that all read
  `unknown` left the attribute alone whatever their reason. A speaker who
  voiced doubt is the sources stating that a control is uncertain, so a
  `hedged` row now qualifies a definite extracted value the way a conflict
  does, quoting the hedge where it has one. `silent`, `unmeasured` and
  `truncated` rows still leave the attribute: the pass not finding an answer
  is weaker evidence than a value extraction stated. Measured over the 1,500
  pairings of archived proposals with archived extracted graphs: 3 of 1,360
  hedged projections sat over a definite extracted value, and all 3 moved the
  graph to the value the reviewed model holds.
- **The `assumptions` list.** An **Assumption** stays the record of a value this
  service inferred into a graph attribute. The catalog's `inferred` basis covers
  predicates the graph has no field for. When a predicate's projection becomes
  authoritative, its Assumption entries derive from the catalog rather than sit
  beside it. Until then neither writes the other.
- **The promotion thresholds.** Phase 6 predeclares them against a published
  baseline, before any tuning.

## Consequences

**Nine facts gain somewhere to live, and ten corpus values stop hiding an
absence.** A stated absence becomes a row a rule can read and an agent can cite,
instead of prose inside a string that reads as a present control.

**Every reader keeps working while the catalog grows.** `control_state` decides
for eleven of the fifteen readers, and rule 9 keeps feeding it. So Phase 2 and
Phase 3 land with no consumer change, and Phase 4 migrates readers one at a
time.

**An artifact grows, and so does the cost of a run.** A model that emits spans
and scopes emits more tokens than one that emits a string per attribute. Phase 6
measures output volume, cost and latency against the baseline, and rule 1's
`truncated` reason is what a bound writes rather than dropping a fact silently.

**A support span is a new place a model can be wrong, and the design refuses to
hide it.** Rule 5 gives a span no way to exist without a verified quote. Rule 7
gives an unverified statement no way to read as verified. So the failure this
layer adds is a visible `unresolved`, rather than an invisible upgrade of a
guess into a fact.

**This ADR may be amended by a numbered ADR after Phase 4 or Phase 6.** It
freezes a contract before the consumers read it, which is what #926 Phase 1
asks for, and measurement is allowed to overturn a rule here.

**What was considered and rejected: six new element attributes.** Add
`mfa_requirement`, `credential_sharing` and the rest as columns on the schema.
It fails for the reason the current fields fail. A column holds one value per
element, read by its leading token, supported by nothing, and scoped to nobody.
The corpus's case 10 value — `sign-in exists for some readers; the mechanism,
its strength and how sessions are handled are not stated` — needs a scope and
three unknowns, and six more columns give it neither.

**What was considered and rejected: a stored conflict record and a stored
coverage record.** #926's data contract names both. Each is derivable from the
assertion rows, and a stored copy is a second reader of one rule that its own
test would agree with. Rule 1 folds coverage into an `unknown` row with a
reason, and rule 3 derives the conflicts.
