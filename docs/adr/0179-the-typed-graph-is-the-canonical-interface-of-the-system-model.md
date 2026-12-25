# 179. The typed graph is the canonical interface of the system model

- **Status**: proposed
- **Date**: 2026-12-25
- **Effort**: [#2920](https://github.com/mstarks01/katra/issues/2920), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 1, 2
  and 13 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107).
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  on what a consumer reads: the typed graph API, and not the catalog query or
  the element attributes; [ADR 0178](0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md),
  on `katra.preparation`, which reads the records and is on the list of
  modules that migrate, and on `katra.graph`, which stays inside the boundary
  as a writer
- **Relates to**: [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md),
  under which a job that the service cannot parse is unreadable;
  [ADR 0037](0037-a-flow-identity-carries-its-endpoint-types.md), whose
  decoders of each flow ID version are open point 3 below
- **Evidence**: the comments on #2913:
  [experiments A and A2](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046413637),
  [test 21](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047311894),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807)
  and [experiment 32](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053224100).
  No person signed a measurement.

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

The two records agree on each write path of the service. Test 21 drove each
answer through the functions that production calls, over three corpus
cases, and the readers agreed after each admitted write. The one gap is a rule in `apply_projection`, which
is #2918.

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
each fact.** The API is the module katra.graph_api. It does not exist on
`main`: #2924 builds it and the boundary lint. This ADR states the rule, and
not the code.

For a fact, the API gives:

- its effective value, and the observations behind it;
- each competing observation;
- each projection, with its status: applied, held back, or rejected with the
  codes of the gate;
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
- **What occurs where the projected model fails the gate is not decided
  here.** It is #2918. The API shows a rejected projection with its gate
  codes, and the accepted answer stays readable.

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
   #2918 is corrected.
2. A package needs facts about relationships or mentions at so many places
   that a second record of each relationship becomes a cost.

### 4. The boundary

**Only the modules of the boundary read the records directly, by design.**

| Kind | Modules on `main` |
| --- | --- |
| The record modules | `katra.system_model`, `katra.assertions` |
| The gate | `katra.validation` |
| The writers | `katra.fact_writes`, `katra.merge`, `katra.graph`, `katra.diagram_model`, `katra.field_capabilities`, `katra.readings` |
| The readers that the adapter calls | `katra.analysis`, `katra.evidence` |
| The adapter | katra.graph_api, which #2924 builds |

- **Each other module that reads the records is on a list of modules that
  migrate.** A module outside the boundary and not on the list fails the lint.
- **The list can only become shorter.** An entry that no longer reads the
  records fails the lint, so its removal is a part of the change that moves
  it.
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
  compatibility adapter.

## Consequences

- **No output of a job changes under this ADR or under #2924.** #2924 adds
  the API and the lint, and no consumer moves. #2925 moves the STRIDE
  Candidate rules, with byte-identical Candidates on the parity inputs.
- **A move costs time on each read.** In experiment 32 the STRIDE Candidate
  rules took about 45% more time on the API, or about 0.7 ms for one job.
- **The list starts long.** On `main`, 51 modules outside the boundary read
  the records, with 420 reads. Experiment 32 read the 50 modules that stay
  after the move of the STRIDE rules: 11 of them need only the members that
  the STRIDE rules need.
- **The ruling on a superseded observation depends on this ADR.** The ADR of
  #2921 keeps a superseded row in the record. That is safe only where the API
  is the one reader of the rows, so the change follows the migration of each
  reader that settles, offers or cites a row.
- **"Graph" has two meanings in the tree.** `katra.graph` and a **Graph Run**
  name the pipeline of nodes (ADR 0178). The typed graph is the interface of
  the system model. A text names the typed graph with the word "typed".

## Open points

Each point needs the maintainer's ruling before this ADR is accepted.

### 1. Is `katra.extraction_gate` in the boundary?

`katra.extraction_gate` computes what the gate makes of an answer of
`extract` or `repair` (`judge_extraction`). ADR 0178 names it as a part of
the division of the validity gate. It reads a model before the gate passes
it. The measurement of experiment 32 put it on the list of modules that
migrate.

- **Option A:** it is a part of the gate, and it is in the boundary.
- **Option B:** it is on the list, and it moves to the API.

**Recommendation: option A.** The API reads the stored record of a job, and
that record holds a valid model only. `katra.extraction_gate` works on an
answer before it is valid, so the API cannot serve it.

### 2. How does the boundary change?

The list can only become shorter, but nothing stops a change that adds a
module to the boundary.

- **Option A:** the boundary changes only by an ADR that amends this one.
- **Option B:** a pull request can add a module to the boundary, with the
  reason in its body.

**Recommendation: option A.** An addition to the boundary is a new direct
reader of the records. Option B makes the lint easy to pass without a move
to the API.

### 3. Does rule 13 change ADR 0037?

ADR 0037 rule 4 keeps the decoder of each flow ID version in the tree
(`FLOW_ID_RULES` in `katra.system_model`). The records under `evals/`, such
as the blessed models and the vote ledger, spell flow IDs. Rule 13 says that
backward compatibility is not necessary for a job.

- **Option A:** rule 13 covers a stored job and its assertion catalog. ADR
  0037 stays as it is.
- **Option B:** rule 13 also removes the duty of ADR 0037 to keep each
  decoder, and this ADR amends ADR 0037.

**Recommendation: option A.** The records under `evals/` are tracked data
that the repository keeps readable. Rule 13 makes compatibility not
necessary. It does not forbid a decoder.
