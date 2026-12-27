# 184. A module that only writes or stores the record joins the boundary, and the schema names are a list

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2940](https://github.com/mstarks01/katra/issues/2940), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records the
  maintainer's two rulings of 2026-12-25 on the writers and the stores
  outside the boundary, and on the schema names, and the
  maintainer's rulings of 2026-12-25 on the two open points of
  [PR #2944](https://github.com/mstarks01/katra/pull/2944). Section 5 records
  the maintainer's rulings of 2026-12-26 on the carriers, from
  [#2977](https://github.com/mstarks01/katra/issues/2977). Sections 1 and 5
  record the standing instruction of the maintainer of 2026-12-26 on the
  modules that leave the list, from
  [#2992](https://github.com/mstarks01/katra/issues/2992), and on
  `katra.links`, from [#2996](https://github.com/mstarks01/katra/issues/2996).
- **Amends**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  section 4: the table of the boundary gains a kind for the modules that only
  write the record or store it, the rule on what is not a read gains a
  list of schema names, and a module outside the boundary that only hands the
  record on is on a list of carriers
- **Amended by**: [#3016](https://github.com/mstarks01/katra/issues/3016), by
  the maintainer's ruling of 2026-12-27, on section 1: the load checks of a
  Report read the typed graph (ADR 0179, section 4)
- **Relates to**: [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md),
  whose rule `readable` in `katra.jobs` holds;
  [ADR 0178](0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md),
  whose `katra.graph` stays in the boundary as a writer
- **Amended by**: [#3019](https://github.com/mstarks01/katra/issues/3019), by
  the maintainer's ruling of 2026-12-27, under which `katra.answer_effects`
  reads the typed graph API and leaves the list of modules that migrate
- **Evidence**: `record_reads()`, the use check and the carrier check of
  `tests/test_record_boundary_lints.py`, run on `main` at the head of each
  change. No person signed a measurement.

## Context

ADR 0179, section 4, puts each module that reads the System Model or the
assertion catalog directly either in the boundary or on the list of modules
that migrate (`MIGRATING`). A module on the list moves to the typed graph API
later. The API stores nothing (ADR 0179, section 1), and it reads only a
valid, stored record (ADR 0179, section 4). So a module that writes the
record, or holds the stored record, cannot move behind the API.

ADR 0179, section 4, counts a read where a module imports a name of a record
module that is not a closed set or a sentinel. By that rule, a name that reads
no record of a job is a read too: a length bound, a rule of the grammar of an
ID, or a row of the predicate registry. A module whose only reads are such
names stays on the list, and no move can take it off.

Today on `main`:

- `tag_classification.with_tag_classification` takes a `SystemModel` and
  returns a copy. In the copy it writes `data_classification` from the asset
  tags of each store, and one **Assumption** for each value that it writes.
  The module reads the record nowhere else.
- `pipeline.answered_state` takes a model, and writes the answered model that
  `fact_writes.answered_model` gives back into the state of a run at
  `STATE_VALID_MODEL`. `_seeded_state` writes the model and the catalog of a
  stored `Checkpoint` into the state of a run, and `_paused` builds a
  `Checkpoint` from the final state of a run. The one name of a record module
  that `katra.pipeline` imports is `SystemModel`, and it uses the name only in
  an annotation. `fact_writes` is a writer of the boundary. `_seeded_state`
  reads `system_model` of the stored `Checkpoint` and gives it to
  `job_controls.applied_controls`, which reads the model to select the
  Controls that apply.
- `jobs.Checkpoint` holds the record of a paused run in its fields
  `system_model: SystemModel` and `assertions: AssertionRecord | None`. Its
  property `assertion_catalog` gives back the catalog of the stored record
  through `catalog_of`. `JobRecord` holds a `Checkpoint` in its field
  `checkpoint`, and in `resumption.checkpoint`. `readable` holds the rule of
  ADR 0179, section 5.
- The writer `capability_reader.with_stated_capabilities` and
  `extraction_gate.judge_extraction` read the keys of
  `SystemModel.capability_facts`.
- `protocol_defaults.states_protocol` and `states_inherently` read the
  protocol text that a caller gives. `SystemModel.stated_protocol_flows`
  gives the flows whose protocol the sources state. `field_capabilities` and
  the writer `with_protocol_defaults` call them.
- `links.link_questions` takes a `SystemGraph` and makes the link questions
  from it. `answer_state` and `assertion_use` call it. `QuestionSet.admit`
  calls `links.check_answers`. The writer `apply_answers` writes the
  `represented-by` rows through `_link_rows`.
- `report.Report` holds `system_model` and `assertions`. Its validator calls
  `validation.self_contained_issues`, which holds the checks on load.
  `graph.assertion_disclosure` counts the observations of the typed graph,
  for the disclaimer.
- `src/katra/__init__.py` re-exports two names of `katra.system_model`,
  `CORE_ASSET_TAGS` and `UNKNOWN`. No caller in `src`, `tests`, `evals`,
  `webapp` or `examples` imports another name of `katra.system_model` from
  `katra`.

## Decision

### 1. A module that only writes the record or stores it joins the boundary

**A module that only writes the record, or only stores it, reads the records
by design.** The typed graph API stores nothing, so such a module cannot move
behind it. The table of ADR 0179, section 4, gains one kind:

| Kind | Modules on `main` | The function or the field |
| --- | --- | --- |
| The writers and the stores | `katra.tag_classification`, `katra.pipeline`, `katra.jobs`, `katra.capability_reader`, `katra.protocol_defaults`, `katra.report`, `katra.answer_state`, `katra.links` | `with_tag_classification`; `answered_state`, `_seeded_state` and `_paused`; the fields `system_model` and `assertions` of `Checkpoint`; `with_stated_capabilities`; `with_protocol_defaults`; the fields `system_model` and `assertions` of `Report`; the fields `model` and `catalog` of `QuestionSet`; `apply_answers` |

- **The ruling named seven modules, and three join.** The test that the
  ruling gives found that four of the seven also read the record for another
  use. By the maintainer's ruling of 2026-12-25, each of the four stays on the
  list of modules that migrate. Its own ticket decides how it leaves the
  list. So the sentence "only writes or stores" stays true for each module of
  this kind. By the standing instruction of the maintainer of 2026-12-26,
  `katra.capability_reader` and `katra.protocol_defaults` are writers of
  the boundary, and `katra.report` is a store of the boundary. By the
  standing instruction of the maintainer of 2026-12-26 on
  [#2996](https://github.com/mstarks01/katra/issues/2996), `katra.links` is
  a writer of the boundary.
- **`katra.capability_reader` joins the boundary as a writer**, by the
  standing instruction of the maintainer of 2026-12-26. The writer
  `with_stated_capabilities` reads the keys of `SystemModel.capability_facts`
  in its own body, and `extraction_gate.judge_extraction` reads the same
  keys. `test_each_writer_and_store_only_writes_the_record_or_stores_it` holds
  it.
- **`katra.protocol_defaults` joins the boundary as a writer**, by the
  standing instruction of the maintainer of 2026-12-26. `states_protocol` and
  `states_inherently` take the protocol text of a flow, and each caller gives
  `flow.protocol`. The method `SystemModel.stated_protocol_flows` is the one
  reader of whether the protocol of a flow is a basis, and the one-reader lint
  of that rule names it. The writer `with_protocol_defaults` reads the flows
  in its own body. `test_each_writer_and_store_only_writes_the_record_or_stores_it`
  holds it.
- **`katra.links` joins the boundary as a writer**, by the standing
  instruction of the maintainer of 2026-12-26. `link_questions` takes a
  `SystemGraph`, and reads the subjects, the facts and the observations of
  `represented-by`, the endpoint nodes and the element names.
  `refuse_disagreeing_facts` and `_disagreeing_keys` are in
  `katra.fact_writes`, and `check_answers` calls the refusal last, so the
  order of the refusals does not change. The writer `apply_answers` writes
  the rows of the link answers through `_link_rows`, which reads the
  components of the model in its own body. `fact_writes.fact_rows` moves
  each row of a Source that a link answer supersedes to the list of
  superseded rows.
  `test_each_writer_and_store_only_writes_the_record_or_stores_it` holds it.
- **The load checks of `katra.report` are a part of the validity gate**, by
  the maintainer's ruling of 2026-12-25. They are in `katra.validation`. By
  the maintainer's ruling of 2026-12-27 on
  [#3016](https://github.com/mstarks01/katra/issues/3016), they refuse a
  duplicate Element ID before they build a graph, and otherwise read one typed
  graph over the parsed Report. The graph holds one element for each ID. On
  the other shapes of an invalid Report that the probe of ADR 0179, section 4,
  ran, the graph gave the same issues as the records.
- **`katra.report` joins the boundary as a store of `Report`**, by the
  standing instruction of the maintainer of 2026-12-26. The load checks are in
  `katra.validation`. The validator of `Report` calls
  `validation.self_contained_issues`. `assertion_disclosure` and
  `disclaimer_for` are in `katra.graph`, their one caller. `Report` has no
  property that reads the coverage of the catalog.
  `test_each_writer_and_store_only_writes_the_record_or_stores_it` holds it.
- **`katra.pipeline` stays in the boundary**, by the maintainer's ruling of
  2026-12-25. It reads no part of the record itself. `katra.job_controls`,
  which reads the model that `katra.pipeline` gives it, stays on the list of
  modules that migrate, and the lint counts its read there.
- **A test holds that each module of this kind only writes the record or
  stores it.** The lint table `WRITERS_AND_STORES` names each module with its
  function or its class.
- **The test checks the place of each use of a record.** A use is each
  occurrence of a name that the module imports with `from` from a record
  module and that is neither vocabulary nor a schema name, or of an attribute of
  `RECORD_ATTRIBUTES`. A use passes where it is in a type annotation, or in
  the body of a function whose return annotation names `SystemModel`,
  `AssertionCatalog` or `AssertionRecord`. Each other use fails.
- **The test cannot see what a function does with the record.** It sees the
  return annotation, and not the body. So it cannot tell a function that writes
  a copy of the record from a function that gives back the stored record
  unchanged, such as `Checkpoint.assertion_catalog`. It does not see a read
  through a name that the lint does not count, such as the attribute
  `system_model` or `catalog`, or through `getattr`. It does not see a use
  through a record module that the module imports whole, such as
  `import katra.system_model as model`; the lint still counts that import as a
  read. It does not see a read in a function of another module that the module
  calls. So `katra.pipeline` passes, although `_seeded_state` gives the stored
  model to `job_controls.applied_controls`. A function in the body of a
  function that returns a whole record passes with it.

The table gives, for each of the four, what it reads for another use in the
current code. These facts serve the ticket of each module, and they are not
decisions.

| Module | The part that reads | Its callers | Why the typed graph API cannot serve it today |
| --- | --- | --- | --- |
| `katra.capability_reader` | No part. The writer `with_stated_capabilities` reads the keys of `SystemModel.capability_facts` in its own body. | `extraction_gate.judge_extraction` reads the same keys | No read to serve: the module is a writer of the boundary. |
| `katra.protocol_defaults` | No part. `states_protocol` and `states_inherently` read the protocol text that the caller gives, and `SystemModel.stated_protocol_flows` reads the flows. | `field_capabilities.with_field_capabilities` and `with_protocol_defaults` | No read to serve: the module is a writer of the boundary. |
| `katra.links` | No part. `link_questions` reads the typed graph, and `refuse_disagreeing_facts` and `_disagreeing_keys` are in `katra.fact_writes`. The writer `apply_answers` reads the components of the model in `_link_rows`. | `answer_state` and `assertion_use` give `link_questions` a typed graph; `QuestionSet.admit` calls `check_answers` | No read to serve: the module is a writer of the boundary. |
| `katra.report` | No part. The load checks are in `katra.validation`, and `assertion_disclosure` and `disclaimer_for` are in `katra.graph`. | `Report._check_self_contained` calls `validation.self_contained_issues`; `graph` calls `disclaimer_for` | No read to serve: the module is a store of the boundary. |

### 2. The schema names are a list

**The lint holds an explicit list of the schema names, `SCHEMA_NAMES`.** An
import of a schema name is not a read. A closed set or a
sentinel stays vocabulary by its type, as ADR 0179 says.

- **A name can be on the list only when it takes no record of a job as an
  argument and returns none.** A test checks this rule from the signature of
  each listed name. A record of a job is the System Model, the assertion
  record, and each model class that a field of one of them holds, at each
  depth.
  - A function passes where each parameter and its return have an annotation,
    and no annotation names a record type. A function with no annotation on a
    parameter or on its return fails. An annotation of `Any`, `object`,
    `BaseModel` or a type variable, at each depth, fails, because it can hold
    a record. The test reads the function inside a
    wrapper, such as one that `functools.cache` wraps. A callable whose
    signature the test cannot read fails.
  - A class passes where it is not a record type and no annotation of its
    fields names a record type or is one of the annotations that fail a
    function. So `Predicate` and `OwnerQuestion` pass.
  - A constant passes where it is not an instance of a record type. A
    mapping passes where each key and each value passes, and a tuple, a list
    or a set passes where each member passes, at each depth. A dataclass
    instance or a model instance passes where its class passes. So
    `REGISTRY`, whose values are `Predicate` rows, passes, and an `int` such as
    `ELEMENT_ID_MAX_CHARS` passes.
- **A test holds that each listed name exists in its record module.**
- **The rule in ADR 0179, section 4, on what is not a read, reads:** a closed
  set or a sentinel, such as `PredicateName`, `SubjectType` or `UNKNOWN`, is
  vocabulary and not a read. A schema name of the list of the lint is not a
  read either. A name is on the list only where it takes no record of a job as
  an argument and returns none.

### 3. A read of a record attribute on another object is listed

**The lint does not count one read of each entry of `OTHER_OBJECTS`.** The
attribute rule reads the name only. So `predicate.subjects` in
`prompts.render_predicates`, which reads `Predicate.subjects` and not the
catalog, counted as a read. The entry names the module, the attribute and the
object, and a test holds that the read is in its module. A second read of the
same attribute in that module counts.

### 4. The package root re-exports no reader of the records

**`src/katra/__init__.py` re-exports no name of `katra.system_model` that the
lint counts as a read.** It re-exports no name of `katra.system_model` at
all, vocabulary included.

### 5. A carrier only hands the record on

**The lint holds a list of carriers, `CARRIERS`, and a test holds that a
carrier reads no field of the record**, by the maintainer's ruling of
2026-12-26. A **Carrier** is a module outside the boundary that receives the
record of a job and only hands it on. The typed graph API stores nothing, so
it cannot give a writer or a check of the validity gate the record. A module
that only hands the record to them cannot move behind the API.

- **The rule for a carrier is strict**, by the maintainer's ruling of
  2026-12-26. A carrier hands the record only to a module of the boundary, or
  to a function of its own module that the same rule checks.
- **The carrier check (`_carrier_faults`) reads the place of each use of a
  record:**
  - A carrier names a record name (a name of a record module that is neither
    vocabulary nor a schema name) only in an import or in a type annotation.
  - A carrier imports no record module whole, such as
    `from katra import system_model`. It reads no record module as an
    attribute of the package root, such as `katra.system_model`.
  - A record value is a parameter or an annotated local name whose annotation
    names a record name, also in a string annotation.
  - A carrier uses a record value only as an argument, by position or by
    keyword, of a call to one of these: a name that the module imports from a
    module of the boundary, an attribute of such a name, or a function at the
    top level of the module.
  - Each other use of a record value fails: an attribute, a method call, a
    comparison, a return, a store, or an argument to another function.
  - A class field whose annotation names a record name fails. A read of an
    attribute of `RECORD_ATTRIBUTES` fails.
- **The check cannot see a record value that has no annotation**, such as
  the result of a call that the carrier stores in a name with no annotation,
  or a parameter that `Any` or `object` annotates. It does not see a record
  that a carrier reads from another object, such as the field `system_model`
  of a `Checkpoint`. It does not see what a module of the boundary does with
  the record.
- **Two modules are carriers**, by the maintainer's ruling of 2026-12-26:

| Module | What it hands the record to |
| --- | --- |
| `katra.job_controls` | `RecordGraph`, `fact_writes.check_fact_answers`, and its own `scope_graph` |
| `katra.early_questions` | `RecordGraph`, `evidence.prepared_model`, `graph_api.record_texts`, and its own `_early_questions` |

  > **Amended by [#3032](https://github.com/mstarks01/katra/issues/3032).**
  > By the maintainer's ruling of 2026-12-27, the two modules receive a typed
  > graph in place of the record, and `CARRIERS` is empty.
  > `Checkpoint.scope_graph` holds the rule of the graph that a scope reads,
  > and a finished job reads it through `Checkpoint.of_report`.
  > `katra.answer_state` builds the graphs that `control_facts` reads, and it
  > gives `refuse_disagreement` the answer check as a function.
  > `early_questions` takes a `RecordGraph`, because its cache key holds
  > `RecordGraph.record_texts`, the JSON of the model and of the catalog,
  > which the typed graph API does not give. The cache key of the bullet
  > below reads `RecordGraph.record_texts`, which raises for each graph that
  > `RecordGraph.of_extracted` does not give. `RecordGraph.of_extracted`
  > projects the model on the first read of it, so a kept list reads no
  > projection.
  > `katra.answer_state` hands `early_questions` a graph, and no record.

- **`katra.early_questions` keys its cache on the text of the record through
  `graph_api.record_texts`.** The function gives the JSON of the model and of
  the catalog, so each key of the cache and each hit stays the same. The
  module reads the elements of the prior through the typed graph, in model
  order, and the name of each element class through the schema name
  `ELEMENT_CLASS_NAMES` of `katra.system_model`.
- **`katra.answer_state` is a store of the boundary, and no carrier**, by the
  standing instruction of the maintainer of 2026-12-26. `QuestionSet` stores
  the model and the catalog in its fields `model` and `catalog`. The carrier
  check refuses the module for three reasons. It stores the record in those
  fields. It compares `catalog is None`. It hands the record to `QuestionSet`
  and to `early_questions`. The module has no read that the use check of a store
  refuses, and `test_each_writer_and_store_only_writes_the_record_or_stores_it`
  holds it. It hands the model or the catalog to `katra.links`, a writer of
  the boundary. It hands the typed graph of the prepared model to
  `katra.answer_effects`. The check does not see what `katra.job_controls`
  does with the model that `katra.pipeline` hands it.
- **`katra.answer_effects` stays on the list of modules that migrate**, by
  the maintainer's ruling of 2026-12-26. `capability_effects` writes one
  statement onto a copy of the model and reads the copy. The typed graph API
  gets no read of a supposed answer before a consumer needs one.

  > **Amended by [#3019](https://github.com/mstarks01/katra/issues/3019).**
  > By the maintainer's ruling of 2026-12-27, the typed graph API gives a
  > supposed graph (ADR 0179, section 2), and `katra.answer_effects` reads it.
  > The module reads no record, and the list of modules that migrate is
  > empty.

## Considered options

- **Put all seven modules of the ruling in the boundary, with a table of the
  reads that the check leaves out.** Rejected by the maintainer's ruling of
  2026-12-25: the sentence "only writes or stores" is then false for four
  modules.
- **Let a read pass where each caller of its function is a module of the
  boundary.** Rejected by the same ruling. `katra.capability_reader` and
  `katra.protocol_defaults` then pass, and `katra.links` and `katra.report`
  still fail.
- **Put `katra.pipeline` back on the list of modules that migrate.** Rejected
  by the maintainer's ruling of 2026-12-25: the module itself reads no part of
  the record.
- **Keep a type rule only, and widen it to an `int` and a mapping of text.**
  Rejected: a type rule cannot tell a registry of rows from a table of
  records, and a function such as `make_element_id` has no type that a rule
  can read as a name that is not a read.
- **Take `subjects` out of `RECORD_ATTRIBUTES`.** Rejected: a later read of
  `AssertionCatalog.subjects` then passes in each module.
- **Keep each carrier on the list of modules that migrate, as an accepted
  exception.** Rejected by the maintainer's ruling of 2026-12-26: nobody can
  then tell a real read from a module that only hands the record on.
- **Let the writers and the checks of the validity gate take a typed graph.**
  Rejected by the same ruling: the API then gives a path back to the stored
  record.
- **Let a carrier also hand the record to a module of the list of modules
  that migrate.** Rejected by the maintainer's ruling of 2026-12-26, which
  keeps the rule strict. That option lets a carrier give the record to a
  module that reads it. Only that option makes `katra.answer_state` a
  carrier.

## Consequences

- The rulings of 2026-12-25 change no output of a job, and no file under
  `src/katra` except `__init__.py`.
- The standing instruction of 2026-12-26 on the four modules
  ([#2992](https://github.com/mstarks01/katra/issues/2992)) changes no
  output of a job. The load checks of a Report are in `katra.validation`, and
  the disclosure of the assertions is in `katra.graph`. The service has no
  coverage figure of the assertion pass.
- The standing instruction of 2026-12-26 on `katra.links`
  ([#2996](https://github.com/mstarks01/katra/issues/2996)) changes the
  output of a job with a link answer. Each `represented-by` row of a Source
  on a principal that the answer names stays in the catalog. `fact_rows`
  marks each unscoped row of them that states no value or names another
  element. A row that names the element of the answer, and a row of another
  scope, stay live. A job with no link answer gives the same output.
- The list of modules that migrate loses ten modules: the three of section 1,
  the five whose imports from a record module are only vocabulary and schema
  names (`katra.api`, `katra.answer_shares`, `katra.controls`,
  `katra.frameworks.stride.record` and `katra.question_kinds`),
  `katra.prompts`, whose imports are schema names and whose one attribute
  read is the read of section 3, and the package root `katra`.
- Three names that a module imports fail the rule of section 2 and are not on
  the list: `attribute_names` and `derive_element_id`, which take an
  **Element**, and `normalize_element_ids`, which takes and returns a
  `SystemModel`. Each module that imports one of them has other reads, so no
  module stays on the list because of them alone.
- A new schema name on the list is a change of the lint, and the test of
  section 2 holds it. A new module of the writers and the stores is a change of
  the boundary, and it needs an ADR that amends ADR 0179.
- Section 5 changes no output of a job and no hit of the cache of the early
  list. It takes two modules off the list of modules that migrate, and it adds
  one schema name, `ELEMENT_CLASS_NAMES`.
- A carrier that gains a read of the record fails the carrier check.
