# 184. A module that only writes or stores the record joins the boundary, and the schema names are a list

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2940](https://github.com/mstarks01/katra/issues/2940), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records the
  maintainer's two rulings of 2026-12-25 on the writers and the stores
  outside the boundary, and on the schema names, and the
  maintainer's rulings of 2026-12-25 on the two open points of
  [PR #2944](https://github.com/mstarks01/katra/pull/2944).
- **Amends**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  section 4: the table of the boundary gains a kind for the modules that only
  write the record or store it, and the rule on what is not a read gains a
  list of schema names
- **Relates to**: [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md),
  whose rule `readable` in `katra.jobs` holds;
  [ADR 0178](0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md),
  whose `katra.graph` stays in the boundary as a writer
- **Evidence**: `record_reads()` and the use check of
  `tests/test_record_boundary_lints.py`, run on `main` at the head of this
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
- `capability_reader.stated_keys` reads `model.capabilities` and returns a
  set of keys. `extraction_gate` and the writer `with_stated_capabilities`
  call it.
- `protocol_defaults.stated_protocol_flows`, `states_protocol` and
  `states_inherently` read the flows and their protocol and return flows or a
  truth value. `field_capabilities` calls each of them, and the writer
  `with_protocol_defaults` calls them through `_flows`.
- `links.link_questions` and `links.check_answers` read the catalog and the
  model to make the link questions and to check the answers.
  `answer_state` and `assertion_use` call them. `apply_answers` writes the
  `represented-by` rows through `_link_rows`.
- `report.Report` holds `system_model` and `assertions`. Its checks on load
  read the record again (`_check_self_contained`, `_envelope_issues`,
  `_contradiction_issues`), its property `assertion_coverage` calls
  `catalog_coverage`, and `assertion_disclosure` counts the rows of the
  catalog for the disclaimer.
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
| The writers and the stores | `katra.tag_classification`, `katra.pipeline`, `katra.jobs` | `with_tag_classification`; `answered_state`, `_seeded_state` and `_paused`; the fields `system_model` and `assertions` of `Checkpoint` |

- **The ruling named seven modules, and three join.** The test that the
  ruling gives found that four of the seven also read the record for another
  use. By the maintainer's ruling of 2026-12-25, each of the four stays on the
  list of modules that migrate. Its own ticket decides how it leaves the
  list. So the sentence "only writes or stores" stays true for each module of
  this kind.
- **The load checks of `katra.report` are a part of the validity gate**, by
  the maintainer's ruling of 2026-12-25. They check a record that the service
  did not yet accept, so the API cannot serve them.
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

The table gives what each of the four reads for another use, from the code on
`main`. These facts serve the ticket of each module, and they are not
decisions.

| Module | The part that reads | Its callers | Why the typed graph API cannot serve it today |
| --- | --- | --- | --- |
| `katra.capability_reader` | `stated_keys`, which reads `model.capabilities` | `extraction_gate.judge_extraction` and `with_stated_capabilities` | `judge_extraction` calls it inside the validity gate, and `with_stated_capabilities` runs on a model that is not yet stored. `SystemGraph` has no member that gives `model.capabilities`. |
| `katra.protocol_defaults` | `stated_protocol_flows`, `states_protocol` and `states_inherently`, which read the flows and their protocol | `field_capabilities.with_field_capabilities`, which `extraction_gate.after_gate` and `evidence.prepared_view` call; `with_protocol_defaults`, through `_flows` | `RecordGraph` takes its `prepared` input from `prepared_view`, which calls these readers. `after_gate` runs on a model that is not yet stored. |
| `katra.links` | `link_questions`, `components`, and `check_answers` with `_refuse_disagreeing_facts` and `_disagreeing_keys` | `answer_state` and `assertion_use`; `_link_rows` also calls `components` | `link_questions`, `components` and `check_answers` read a stored record. But `_disagreeing_keys` reads the catalog that `apply_answers` builds in memory, and `_link_rows` calls `components` on the catalog of a run. Neither catalog is stored. |
| `katra.report` | `assertion_coverage`, which calls `catalog_coverage`, and `assertion_disclosure`, which counts the rows of the catalog; the load checks, which are a part of the validity gate | no module of the service reads `assertion_coverage`; `graph` calls `assertion_disclosure` through `disclaimer_for` | `graph` calls `disclaimer_for` while it builds a report that is not yet stored. The load checks hold six uses that the use check refuses (`_check_self_contained`, `_envelope_issues` and `_contradiction_issues`), and they return `Self` or `list[str]`. |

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
lint counts as a read.** It re-exports only `CORE_ASSET_TAGS` and `UNKNOWN`,
which are vocabulary by their type.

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

## Consequences

- No output of a job changes. No file under `src/katra` changes, except
  `__init__.py`.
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
