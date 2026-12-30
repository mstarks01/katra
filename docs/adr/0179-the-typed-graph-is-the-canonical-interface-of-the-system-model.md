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
  boundary, and the schema names that are not a read are a list;
  [#2986](https://github.com/mstarks01/katra/issues/2986), by the
  maintainer's ruling of 2026-12-26, under which `katra.graph.prepare_analysis`
  projects the catalog and `katra.preparation` reads only the typed graph, so
  `katra.preparation` is not on the list of modules that migrate;
  [#2992](https://github.com/mstarks01/katra/issues/2992), by the standing
  instruction of the maintainer of 2026-12-26, under which
  `katra.capability_reader`, `katra.protocol_defaults`, `katra.report` and
  `katra.answer_state` join the boundary as writers and stores (ADR 0184,
  section 1); [#2996](https://github.com/mstarks01/katra/issues/2996),
  by the standing instruction of the maintainer of 2026-12-26, under which
  `katra.links` joins the boundary as a writer (ADR 0184, section 1);
  [#3016](https://github.com/mstarks01/katra/issues/3016), by the
  maintainer's ruling of 2026-12-27, under which the load check of a Report
  reads the typed graph (section 4);
  [#3019](https://github.com/mstarks01/katra/issues/3019), by the
  maintainer's rulings of 2026-12-27, under which the API gives the supposed
  graph that `katra.answer_effects` reads, the list of modules that migrate
  is empty, and the API has no member `projections`;
  [#3036](https://github.com/mstarks01/katra/issues/3036), by the
  maintainer's rulings of 2026-12-27, under which a `mypy` plugin holds the
  boundary of section 4 on the types of the code, the lists of the lint by
  name are removed, and `katra.readings` leaves the boundary;
  [#3081](https://github.com/mstarks01/katra/issues/3081), by the
  maintainer's approval of a guard for the harness, under which the plugin
  covers `evals/` (section 4);
  [#3091](https://github.com/mstarks01/katra/issues/3091), by its finding G07,
  under which a projection has the status `qualified` or `guarded` (section 2);
  [#3123](https://github.com/mstarks01/katra/issues/3123), section 3 of its
  design, under which a lookup of facts names its scope (section 2);
  [#3142](https://github.com/mstarks01/katra/issues/3142), item 3, under which a
  lookup in each scope gives only its settled facts (section 2)
- **Amended by**: the moves of
  [#2913](https://github.com/mstarks01/katra/issues/2913), after which no module
  outside the boundary of section 4 reads the records
- **Evidence**: the comments on #2913:
  [experiments A and A2](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046413637),
  [test 21](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047311894),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807)
  and [experiment 32](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053224100);
  the probe of [#3016](https://github.com/mstarks01/katra/issues/3016) at
  `3225bd916` for section 4; the study of the lint by name at `63ec2a3f6`,
  and the plugin runs of [#3036](https://github.com/mstarks01/katra/issues/3036)
  on `main` and at `d113cabe9`, for section 4. No person signed a measurement.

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
> no module of the service reads the records, and the `mypy` run refuses a read
> ([#3036](https://github.com/mstarks01/katra/issues/3036)). The STRIDE
> Candidate rules read the typed graph only.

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
state the specification of each member. The `mypy` plugin
`tests/record_boundary_plugin.py` and the import rule of
`tests/test_record_boundary_lints.py` hold the boundary of section 4.

For a fact, the API gives:

- its effective value, and the observations behind it;
- each observation that competes with the effective value;
- the projection into each attribute, with its status: applied, qualified,
  guarded, held back, answered, or rejected with the codes of the gate;
- its scope;
- an unknown, with its reason;
- a mention, with its resolution.

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), finding
> G07 and design item 1, on 2026-12-28.** The statuses `qualified` and `guarded`
> are apart from `applied`, so a status says if the attribute holds the
> proposed value. The state of a fact group (`FactGroup.state`) reads each scope:
> a conflict at one scope gives `conflicting`, and an open scope gives
> `unknown`, also where another scope is settled.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123), section
> 3 of its [design](https://github.com/mstarks01/katra/issues/3123#issuecomment-8168635494),
> on 2026-12-29.** A lookup of facts names its scope: `facts` has no default for
> it, and a call that omits it fails in `mypy` and at run time. This replaces the
> rule of the #3091 note above for `FactGroup.state`.
>
> - A lookup with a scope gives the facts of that scope alone, and
>   `FactGroup.state` reads that scope alone. So an open fact of one scope and a
>   settled value of another scope each have their own state. The empty scope
>   `()` is the fact that names no qualifier. It does not say that the fact holds
>   everywhere (ADR 0034).
> - A reader that wants the facts of every scope says so with `ANY_SCOPE`, and
>   gets an `AcrossScopes`. This value gives only its settled facts, as a
>   `SettledFacts` ([#3142](https://github.com/mstarks01/katra/issues/3142), item
>   3). A reader of one fact reads them through `each_scope`. A reader that joins
>   two facts gives them to `katra.scopes.join_scopes`, which applies the join
>   rule of ADR 0034 and returns the facts with the decision.
> - The plugin `tests/record_boundary_plugin.py` holds this rule in
>   `katra.frameworks`. ADR 0034 gives its parts.

> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), design
> item 3, on 2026-12-28.** The graph of a Report gives the extracted value of
> each attribute, and the status and the gate codes of each projection, from
> the record of the job (ADR 0180, section 6). A graph that holds no such record
> gives `None`, which reads as not available.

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
| The writers | `katra.fact_writes`, `katra.merge`, `katra.graph`, `katra.diagram_model`, `katra.field_capabilities` |
| The writers and the stores (ADR 0184, section 1) | `katra.tag_classification`, `katra.pipeline`, `katra.jobs`, `katra.capability_reader`, `katra.protocol_defaults`, `katra.report`, `katra.answer_state`, `katra.links` |
| The readers that the adapter calls | `katra.analysis`, `katra.evidence` |
| The adapter | `katra.graph_api` |

The plugin `tests/record_boundary_plugin.py` lists these modules in
`BOUNDARY`.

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
  migrate.**
  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > By the maintainer's ruling of 2026-12-27, the list and its table of
  > reasons are removed. No module outside the boundary reads the records.
- **The list can only become shorter.**
  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > The list is removed, by the same ruling.
- **The boundary changes only by an ADR that amends this ADR**, by the
  maintainer's ruling of 2026-12-25. A reason in a pull request is not
  sufficient. A new module in the boundary is one more module that knows the
  stored shape, and that is a decision about the architecture.
- **A module reads the records** where it imports a name from a record module
  that is not vocabulary, or where it reads an attribute that only the records
  hold. A closed set or a sentinel, such as `PredicateName`, `SubjectType` or
  `UNKNOWN`, is vocabulary and not a read.
  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > By the maintainer's ruling of 2026-12-27, a rule on types replaces the
  > rule on names. The rule follows.
- **Outside the boundary, no code reads an attribute of a value of a record
  class, calls a method on one, or holds an expression that gives one**, by
  the maintainer's ruling of 2026-12-27. The scope is `src/katra` and
  `webapp`. `examples/` is outside, because a caller of the public API reads
  the Report that it gets.
  - A record class is a class of `RECORD_CLASSES` in
    `tests/record_boundary_plugin.py`, or a class whose MRO holds one. The
    list names `SystemModel`, `ModelIndex`, `_Element`, `Assumption`,
    `CapabilityStatement` and `BoundaryCrossing` of `katra.system_model`, and
    `AssertionCatalog`, `AssertionRecord` and `Assertion` of
    `katra.assertions`. `_Element` gives the five element classes. A class
    that only a field of a record holds, such as `Citation`, `ElementControl`,
    `Subject`, `SupportSpan`, `SpanSection`, `Qualifier` or `CatalogIssue`, is
    not on the list, so the rule does not refuse a read of it. Such a class is
    in `PARTS` of `tests/test_record_boundary_lints.py`.
    `test_each_model_class_of_a_record_is_a_record_class_or_a_part` holds that
    each model class that a field of the System Model or of the assertion
    record holds, at each depth, is a record class or a part. So a new field
    that holds a new model class fails until the class has its kind.
  - The plugin runs in the `mypy` run that CI and the pre-push hook make.
    `pyproject.toml` names it under `[tool.mypy]`. Each fault fails the run
    with the error code `record-boundary`, and the message tells the author
    to read the typed graph API.
  - The plugin reads an attribute through `get_attribute_hook`, a method call
    through `get_method_hook`, and a function call or a class call through
    `get_function_hook`. It refuses the site where the value before the dot is
    a record, or where the result holds a record: as a member of a union, as
    an item of a tuple, or as a type argument, such as the `SystemModel` of
    `list[SystemModel]`.
  - A module that only stores a record in a field holds a record value, and
    the rule refuses it outside the boundary. Its field names a record class,
    so the import rule below refuses it, and the value that it stores comes
    from an expression that gives a record. So `katra.jobs`, `katra.report`
    and `katra.answer_state` stay in the boundary as stores.
  - **Only a module of the boundary imports a record class**, by the same
    ruling. `test_only_a_module_of_the_boundary_imports_a_record_class`
    holds it. The test reads each file that `_importers` names for a record
    module, and it refuses a file outside the boundary that binds a record
    class or a record module. An import of vocabulary, such as `UNKNOWN`, is
    not a fault.
- **A module of the writers and the stores touches a record only in the
  functions and the classes that a table names**, by the maintainer's ruling
  of 2026-12-27. The plugin reads the table `WRITERS`. It finds the
  definition at the top level of the module that holds the line of each site,
  so a nested function, a lambda and a method count as a part of the function
  or the class that holds them. A site at the module level, or in a definition
  that the table does not name, fails. The table also names the functions and
  the class `Analysis` of `katra.graph`.
- **A consumer names `SystemGraph` in a signature, and not `RecordGraph`**,
  by the maintainer's ruling of 2026-12-27. The plugin reads the signature of
  each call through `get_function_signature_hook` and
  `get_method_signature_hook`. A call of a function outside the boundary whose
  parameters or return name `RecordGraph` fails, unless the table
  `ADAPTER_SITES` names the function with the reason. The one site is
  `katra.early_questions.early_questions`: its cache key reads
  `RecordGraph.record_texts`, which `SystemGraph` does not give.
- **Under `evals/`, only a module that a table names reads a record**, by the
  maintainer's approval in
  [#3081](https://github.com/mstarks01/katra/issues/3081). The table
  `HARNESS_READERS` of the plugin holds the modules, grouped under the
  reason: a check or a score of the record itself, such as before the validity
  gate; a record that the module builds or changes on purpose; a record from a
  stored file; or a stored record that the module gives to code that takes the
  record.
  - The plugin refuses each read in each other module, so a new module fails
    until it reads the typed graph.
  - An entry whose module reads no record fails the same run, so no entry
    stays that no read needs. A run on a warm cache can miss the entry of a
    module that holds no attribute read and no call, and the run with no cache
    in CI refuses it. The plugin gives each module of the table an
    ignore of `record-boundary` on line 1, and it puts each refusal of the
    module there. The option `warn_unused_ignores` of `mypy` refuses an ignore
    that no refusal uses. The test
    `test_each_module_of_the_harness_table_is_in_one_group_and_mypy_checks_it`
    refuses an entry whose module `mypy` does not check.
  - The rule covers the files that `mypy` checks. `evals/runs/` and
    `evals/experiments/` are outside. The import rule and the rule on
    `RecordGraph` in a signature do not cover `evals/`.
- **`katra.readings` leaves the boundary**, by the maintainer's ruling of
  2026-12-27. A run of the plugin that put no module in the boundary found no
  site in `katra.readings`, and the module imports no name of a record
  module. Each other module of the boundary has sites in that run: from 5 in
  `katra.capability_reader` to 494 in `katra.assertions`, and each definition
  of `WRITERS` holds a site. So no other module
  leaves.
- The reason is measured. A study at `63ec2a3f6` found that 43 of the reads
  that the lint by name counted were reads of another object. The lint missed
  one real read. 19 of its 23 edits were upkeep of its own lists, and it
  caught no fault in 97 pull requests. At `d113cabe9`, the commit before
  [#3034](https://github.com/mstarks01/katra/issues/3034), the plugin finds
  the read of `Report.assertions` in `katra.assertion_use` that the lint by
  name missed. On `main`, the `mypy` run with the plugin gives the same result
  as before.
- **The rule on types has known gaps.** It does not see a value of type `Any`,
  a parameter with no annotation, a read through `getattr`,
  `operator.attrgetter` or `vars`, or a read of the raw JSON or of a dict that
  `model_dump` or `dataclasses.asdict` gives. It does not see a method that the
  code takes as a value and does not call, or a record behind a type alias
  inside a union, a tuple or a type argument. It does not see a value whose
  type is a type variable or a base class, such as `BaseModel`. It does not see
  a record inside a `TypedDict` or a `NamedTuple`, or a record that a parameter
  gives, where the code only hands it on or makes a text or a dict of it. A
  `# type: ignore` with no code hides a refusal on its line, and on line 1 it
  hides each refusal of the file. `mypy` does not check code that it finds
  unreachable. The signature check sees a function only at a call, and it
  refuses the call in the file of the caller, also in a file outside the scope.
  Where the plugin refuses a site in a trial of mypy, such as the inference of
  a lambda, mypy can give other errors on the same lines. The import rule does
  not see an import under `if TYPE_CHECKING:` in a file that imports no record
  module elsewhere, because `_importers` skips that block, or a record module
  that a plain `import katra.system_model` binds.
- **A `mypy` run takes more time with the plugin.** In two runs at
  `0eb35e4f3`, with a form of the plugin that searched only a union, a run
  with no cache took 52.5 s without the plugin and 57.9 s with it, and a run
  on a warm cache took 1.1 s in each form. One run with no cache of each form
  of the plugin that also searches tuples and type arguments, on a machine
  with other load, took 62.7 s without the plugin and 72.3 s with it, about
  15% more. One run with no cache at `9156c7617`, with the rule for the service
  only, took 62.5 s, and one with the rule for `evals/` also took 64.5 s. Each
  edit of the plugin file makes the cache of `mypy` stale, so the next run
  checks each module again.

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
