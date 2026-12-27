# 179. The typed graph is the canonical interface of the system model

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2920](https://github.com/mstarks01/katra/issues/2920), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 1, 2
  and 13 of the [second statement
  of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107).
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  on what a consumer reads: the typed graph API, and not the catalog query or
  the element attributes;
  [ADR 0178](0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md),
  on `katra.preparation`, which reads the records and is on the list of
  modules that migrate, and on `katra.graph`, which stays inside the boundary
  as a writer
- **Relates to**:
  [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md),
  under which a job that the service cannot parse is unreadable;
  [ADR 0037](0037-a-flow-identity-carries-its-endpoint-types.md), whose
  decoder of each flow ID version stays for the records under `evals/`,
  because rule 13 covers a stored job and its assertion catalog only
- **Amended by**:
  [ADR 0184](0184-a-module-that-only-writes-or-stores-the-record-joins-the-boundary-and-the-schema-names-are-a-list.md),
  on section 4: a module that only writes the record or stores it joins the
  boundary, the schema names that are not a read are a list, and a module
  that only hands the record on to the boundary is on a list of carriers;
  [#2986](https://github.com/mstarks01/katra/issues/2986), by the
  maintainer's ruling of 2026-12-26, under which `katra.graph.prepare_analysis`
  projects the catalog and `katra.preparation` reads only the typed graph, so
  `katra.preparation` is not on the list of modules that migrate;
  [#2992](https://github.com/mstarks01/katra/issues/2992), by the standing
  instruction of the maintainer of 2026-12-26, under which
  `katra.capability_reader`, `katra.protocol_defaults`, `katra.report` and
  `katra.answer_state` join the boundary as writers and stores (ADR 0184,
  sections 1 and 5); [#2996](https://github.com/mstarks01/katra/issues/2996),
  by the standing instruction of the maintainer of 2026-12-26, under which
  `katra.links` joins the boundary as a writer (ADR 0184, section 1);
  [#3016](https://github.com/mstarks01/katra/issues/3016), by the
  maintainer's ruling of 2026-12-27, under which the load check of a Report
  reads the typed graph (section 4);
  [#3019](https://github.com/mstarks01/katra/issues/3019), by the
  maintainer's rulings of 2026-12-27, under which the API gives the supposed
  graph that `katra.answer_effects` reads, the list of modules that migrate
  is empty, and the API has no member `projections`
- **Evidence**: the comments on #2913:
  [experiments A and A2](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046413637),
  [test 21](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047311894),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807)
  and [experiment 32](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053224100);
  the probe of [#3016](https://github.com/mstarks01/katra/issues/3016) at
  `3225bd916` for section 4. No person signed a measurement.

## Context

A job stores two records of its system. The **System Model**
(`katra.system_model.SystemModel`) holds the five element types. The
assertion catalog (`katra.assertions.AssertionCatalog`) holds the
**Assertions**. Where a predicate projects into an element attribute, code
computes the attribute from the rows (`project` and `apply_projection` in
`katra.assertions`, ADR 0034).

Each consumer reads the two records directly. So each consumer must know how
the rows, the attributes and the projections combine into one meaning. On
`main`, 60 modules besides the two record modules read the records. The
STRIDE Candidate rules alone make 57 reads of the records.

> **Amended by
> [ADR 0184](0184-a-module-that-only-writes-or-stores-the-record-joins-the-boundary-and-the-schema-names-are-a-list.md)
> and the moves of [#2913](https://github.com/mstarks01/katra/issues/2913).**
> A consumer reads the typed graph API. Outside the boundary of section 4,
> no module reads the records. The list of modules that migrate is empty, and
> the lint holds it in `MIGRATING` and `HELD_ON_MIGRATING` in
> `tests/test_record_boundary_lints.py`. No module is a **Carrier** (ADR
> 0184, section 5, as [#3032](https://github.com/mstarks01/katra/issues/3032)
> amends it). The STRIDE Candidate rules read the typed graph only.

The two records agree on each write path of the service. Test 21 drove each
answer through the functions that production calls, over three corpus
cases, and the readers agreed after each admitted write. The one gap is a
rule in `apply_projection`, and #2918 holds it.

## Decision

### 1. The typed graph is the canonical interface

**The typed graph is the canonical interface of the system model.** A
consumer reads the nodes, the typed relationships and the facts of a job
through it.

- **The System Model and the assertion catalog stay the one stored record of
  a job.** The typed graph stores nothing.
- **The five element types stay as a projection.** The typed graph gives them
  to the present consumers. The schema of the System Model does not change.

### 2. A typed graph API reads the stored record

**A typed graph API reads the stored record and gives one interpretation of
each fact.** The API is the module `katra.graph_api`, and its docstrings
state the specification of each member. `tests/test_record_boundary_lints.py`
holds the boundary of section 4.

For a fact, the API gives:

- its effective value, and the observations behind it;
- each observation that competes with the effective value;
- the projection into each attribute, with its status: applied, held back,
  answered, or rejected with the codes of the gate;
- its scope;
- an unknown, with its reason;
- a mention, with its resolution.

The ADR of #2921 defines a fact, an observation, a projection and a
question. The ADR of #2922 defines a relationship and a mention.

- **A new consumer reads the API, and not the records.**
- **The specification of each member is a part of the module.** A second
  implementation must give the same answer from the specification alone.
- **The adapter over the present records calls the repository's own
  readers**, such as `settled`, `project`, `apply_projection` and
  `prepared_view`. It does not copy a rule. A second implementation in the
  test tree holds its own settle logic, written from the specification, and
  the tests hold the two against each other.
- **The gate refuses only the projections that fail** (ADR 0180, section
  9). The API shows each rejected projection with its gate codes. Each other
  projection applies, and an accepted answer applies too.

The protocol `SystemGraph` has these members:

| What a member reads | Members |
| --- | --- |
| The nodes | `nodes`, `subject_nodes`, `attribute_names` |
| An element | `attribute`, `citations`, `quoted_citations`, `held_assets`, `assets` |
| The Assumptions | `assumed_zones`, `assumed_values` |
| The capabilities | `capability_states`, `capability_facts`, `supposed` |
| The facts and the observations | `facts`, `observations`, `held_open_attributes`, `contradicted`, `conflicts`, `evidence` |
| The relationships and the Data Flows | `relationships`, `crossings`, `through_paths`, `flow_ends`, `flows_at`, `reachable_from` |

`attribute` gives the projection into the attribute with its value. A
member that lists each projection of the job is added with its first
consumer, by the maintainer's ruling of 2026-12-27.

**A supposed statement is never stored.** `supposed` gives the graph of the
same job with the statement of one possible answer to a capability question
written in, and the graph that it comes from does not change. The adapter writes
the statement with `capability_statements` of `katra.fact_writes`, the
writer of a capability answer, onto a copy of the prepared model. No store,
no record and no stored form holds the supposed graph or its statement.
`katra.answer_effects` reads the open capabilities of the supposed graph for
each possible answer, by the maintainer's ruling of 2026-12-27.

### 3. A native graph store is not a goal

**The typed graph is not a stored record, and no work builds a native graph
store.** Test 27 found no gain on each of three measures:

- **Findings between frameworks:** each layer reads the same graph view in
  both shapes. The views were equal in 58 of 58 replays (experiment A).
- **Expansion:** the types of a privacy package took 217 lines of `src` on
  the present records and 256 on the store. The present records held each
  need of the package with small edits of closed sets.
- **Size:** the settle logic of the store was 16% larger than the present
  functions that it replaces.

Two triggers reopen the question:

1. A second defect of the class "a derived copy is out of date" occurs after
   the fix of #2918 merges.
2. A package needs facts about relationships or mentions at so many places
   that a second record of each relationship becomes a cost.

### 4. The boundary

**Only the modules of the boundary read the records directly, by design.**

| Kind | Modules on `main` |
| --- | --- |
| The record modules | `katra.system_model`, `katra.assertions` |
| The validity gate | `katra.validation`, `katra.extraction_gate` |
| The writers | `katra.fact_writes`, `katra.merge`, `katra.graph`, `katra.diagram_model`, `katra.field_capabilities`, `katra.readings` |
| The writers and the stores (ADR 0184, section 1) | `katra.tag_classification`, `katra.pipeline`, `katra.jobs`, `katra.capability_reader`, `katra.protocol_defaults`, `katra.report`, `katra.answer_state`, `katra.links` |
| The readers that the adapter calls | `katra.analysis`, `katra.evidence` |
| The adapter | `katra.graph_api` |

The lint lists these modules in `BOUNDARY`. A **Carrier** is outside the
boundary: it receives the record and only hands it on to a module of the
boundary or to a function of its own (ADR 0184, section 5). `CARRIERS` is
empty: `katra.job_controls` and `katra.early_questions` receive a typed graph
([#3032](https://github.com/mstarks01/katra/issues/3032)).

- **`katra.extraction_gate` is a part of the validity gate**, by the
  maintainer's ruling of 2026-12-25. The gate runs before the service accepts
  a model. The gate must refuse a model of each shape that the typed graph
  cannot hold, so the typed graph cannot serve it.
- **The load check of a Report reads the typed graph**, by the maintainer's
  ruling of 2026-12-27 on
  [#3016](https://github.com/mstarks01/katra/issues/3016).
  `validation.self_contained_issues` refuses a duplicate Element ID before it
  builds the graph, with an issue that names the ID. This is the one shape of
  a parsed Report that the graph cannot hold, because the graph holds one
  element for each ID. Where no Element ID repeats, the check builds one graph
  over the embedded model and catalog with `RecordGraph.of_projected`, and the
  checks of the grounds and of the Sources of the claims read that graph.
- The reason is measured. A probe at `3225bd916`
  ([#3016](https://github.com/mstarks01/katra/issues/3016)) ran the record
  forms and the graph forms of these checks on 3,180 invalid Reports of 31
  shapes and on the 4,425 Report loads of the test suite. The two forms gave
  the same issues for each shape except a duplicate Element ID.
- **Each other module that reads the records is on a list of modules that
  migrate.** A module outside the boundary that is neither on the list nor a
  Carrier fails the lint (ADR 0184, section 5).
- **The list can only become shorter.** An entry that reads no record fails
  the lint, so its removal is a part of the change that moves it. The lint
  holds the list in `HELD_ON_MIGRATING` in `tests/test_record_boundary_lints.py`,
  with the reason that each module stays (ADR 0184, section 5).
- **The boundary changes only by an ADR that amends this ADR**, by the
  maintainer's ruling of 2026-12-25. A reason in a pull request is not
  sufficient. A new module in the boundary is one more module that knows the
  stored shape, and that is a decision about the architecture.
- **A module reads the records** where it imports a name from a record module
  that is not vocabulary, or where it reads an attribute that only the records
  hold. A closed set or a sentinel, such as `PredicateName`, `SubjectType` or
  `UNKNOWN`, is vocabulary and not a read.

### 5. Backward compatibility is not necessary

**A schema or registry change can make an older job unreadable.** The service
builds no historical reader, no migration and no parallel format to keep an
older job readable. The API reads the records of the present schema version
and the present registry version only.

The present code holds this rule:

- `readable` in `katra.jobs` refuses a record of another schema version
  (ADR 0095).
- `catalog_issues` in `katra.assertions` refuses a catalog of another
  registry version with `wrong-registry-version`, and `quarantine` keeps none
  of its rows.
- [Report Schema](../Report-Schema.md) states that the service has no
  compatibility adapter for a report or for the assertion layer.

**This rule covers a stored job and its assertion catalog only**, by the
maintainer's ruling of 2026-12-25. A person can run a stored job again. ADR
0037 stays as it is: the decoder of each flow ID version stays in the tree for
the records under `evals/`. A Baseline, a signed reference claim and the votes
of a **Review Sitting** hold paid runs and the marks of a person, and nobody
can make them again at no cost.

## Consequences

- **No output of a job changes under this ADR or under #2924.** #2924 adds
  the API and the lint, and no consumer moves. #2925 moves the STRIDE
  Candidate rules, with byte-identical Candidates on the parity inputs.
- **A move costs time on each read.** In experiment 32 the STRIDE Candidate
  rules took about 45% more time on the API, or about 0.7 ms for one job.
- **The list starts long.** On `main`, 50 modules outside the boundary read
  the records, with 417 reads. Experiment 32 read the modules on its list
  after the move of the STRIDE rules: 11 of 50 need only the members that the
  STRIDE rules need.
- **The ruling on a superseded observation depends on this ADR.** The ADR of
  #2921 keeps a superseded row in the record. That is safe only where the API
  is the one reader of the rows, so the change follows the migration of each
  reader that settles, offers or cites a row.
- **"Graph" has two meanings in the tree.** `katra.graph` and a **Graph Run**
  name the pipeline of nodes (ADR 0178). The typed graph is the interface of
  the system model. A text names the typed graph with the word "typed".
