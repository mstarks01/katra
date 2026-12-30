# 184. A module that only writes or stores the record joins the boundary, and the schema names are a list

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2940](https://github.com/mstarks01/katra/issues/2940), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records the
  maintainer's two rulings of 2026-12-25 on the writers and the stores
  outside the boundary, and on the schema names, and the
  maintainer's rulings of 2026-12-25 on the two open points of
  [PR #2944](https://github.com/mstarks01/katra/pull/2944), and the
  maintainer's rulings of 2026-12-26 from
  [#2977](https://github.com/mstarks01/katra/issues/2977), which the removed
  section 5 held. Section 1 records the standing instruction of the
  maintainer of 2026-12-26 on the modules that leave the list, from
  [#2992](https://github.com/mstarks01/katra/issues/2992), and on
  `katra.links`, from [#2996](https://github.com/mstarks01/katra/issues/2996).
- **Amends**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  section 4: the table of the boundary gains a kind for the modules that only
  write the record or store it, and the rule on what is not a read gains a
  list of schema names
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
- **Amended by**: [#3032](https://github.com/mstarks01/katra/issues/3032), by
  the maintainer's ruling of 2026-12-27, under which `katra.job_controls` and
  `katra.early_questions` receive a typed graph in place of the record
- **Amended by**: [#3036](https://github.com/mstarks01/katra/issues/3036), by
  the maintainer's rulings of 2026-12-27, under which the `mypy` plugin
  `tests/record_boundary_plugin.py` reads the table of the writers and the
  stores of section 1, the lists of sections 2 and 3 are removed, and the
  section on the carriers is removed (ADR 0179, section 4)
- **Evidence**: the use check of
  `tests/test_record_boundary_lints.py`, run on `main` at the head of each
  change; for the amendment of #3036, the plugin run with no module in the
  boundary, at `0eb35e4f3`. No person signed a measurement.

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
  gives `job_controls.applied_controls` the typed graph of the stored
  `Checkpoint`, from `Checkpoint.scope_graph`, and that function selects the
  Controls that apply from the graph.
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
  keys. The table `WRITERS` of the plugin holds it.
- **`katra.protocol_defaults` joins the boundary as a writer**, by the
  standing instruction of the maintainer of 2026-12-26. `states_protocol` and
  `states_inherently` take the protocol text of a flow, and each caller gives
  `flow.protocol`. The method `SystemModel.stated_protocol_flows` is the one
  reader of whether the protocol of a flow is a basis, and the one-reader lint
  of that rule names it. The writer `with_protocol_defaults` reads the flows
  in its own body. The table `WRITERS` of the plugin holds it.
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
  superseded rows. The table `WRITERS` of the plugin names `apply_answers`,
  `_link_rows`, `_linked`, the link step, and `_link_issues`, which
  `check_answers` runs. It also names the writer of a set of answers into a
  record, `answered_record`, and its check: `tried_losses`, `answer_losses`,
  `_lost_places` and `_source_rows` (ADR 0180, section 5).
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
  property that reads the coverage of the catalog. The table `WRITERS` of the
  plugin holds it.
- **`katra.pipeline` stays in the boundary**, by the maintainer's ruling of
  2026-12-25. It reads no part of the record itself.
- **A test holds that each module of this kind only writes the record or
  stores it.** The lint table `WRITERS_AND_STORES` names each module with its
  function or its class.

  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > By the maintainer's ruling of 2026-12-27, the `mypy` plugin holds the
  > claim, and the separate test and its table go. The table `WRITERS` of
  > `tests/record_boundary_plugin.py` names the functions and the classes at
  > the top level of each module that may touch a record. In a module of the
  > table, the plugin refuses each read of a record, and each expression that
  > gives one, outside those definitions (ADR 0179, section 4). The table also
  > names the definitions of `katra.graph` that touch a record. In a run on
  > `0eb35e4f3`, the type rule found sites in definitions that the use check
  > did not see: `AnswerState` and `question_set` of `katra.answer_state`,
  > `_linked`, `_link_rows` and `_link_issues` of `katra.links`, and 21
  > definitions of `katra.graph`. The table names each of them.

- **The test checks the place of each use of a record.**

  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > The plugin reads the type of each value, and not a name.

- **The test cannot see what a function does with the record.**

  > **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
  > The plugin sees each read of a record in a named definition, and it
  > allows each one. So the table claims that each named definition only
  > writes the record or stores it, and the plugin cannot see whether a read
  > in it serves another use. ADR 0179, section 4, states the known gaps of
  > the rule on types.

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

> **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
> By the maintainer's ruling of 2026-12-27, the list and its check of the
> signatures are removed, with each rule below. The import rule of ADR 0179,
> section 4, refuses only a record class, and the plugin reads the type of
> each value. So a name that takes no record needs no list.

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

> **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
> By the maintainer's ruling of 2026-12-27, the list `OTHER_OBJECTS` is
> removed. The plugin reads the type of the object, so a read of the same
> name on another object is not a fault.

### 4. The package root re-exports no reader of the records

**`src/katra/__init__.py` re-exports no name of `katra.system_model` that the
lint counts as a read.** It re-exports no name of `katra.system_model` at
all, vocabulary included.

> **Amended by [#3036](https://github.com/mstarks01/katra/issues/3036).**
> The lint by name is removed. The import rule of ADR 0179, section 4, refuses
> an import of a record class in `src/katra/__init__.py`, because the package
> root is outside the boundary.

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
- **Let the writers and the checks of the validity gate take a typed graph.**
  Rejected by the maintainer's ruling of 2026-12-26: the API then gives a path
  back to the stored record.

## Consequences

- The rulings of 2026-12-25 change no output of a job, and no file under
  `src/katra` except `__init__.py`.
- The standing instruction of 2026-12-26 on the four modules
  ([#2992](https://github.com/mstarks01/katra/issues/2992)) changes no
  output of a job. The load checks of a Report are in `katra.validation`, and
  the disclosure of the assertions is in `katra.graph`. The service has no
  coverage figure of the assertion pass.
- The standing instruction of 2026-12-26 on `katra.links`
  ([#2996](https://github.com/mstarks01/katra/issues/2996)) changes the output
  of a job with a link answer. Each `represented-by` row of a Source on a
  principal that the answer names stays in the catalog. `fact_rows` moves each
  unscoped row of them that states no value or names another element to
  `AssertionCatalog.superseded`, with its value. A row that names the element
  of the answer, and a row of another scope, stay in the entries. A job with
  no link answer gives the same output.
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
- A new module of the writers and the stores is a change of the boundary,
  and it needs an ADR that amends ADR 0179.
