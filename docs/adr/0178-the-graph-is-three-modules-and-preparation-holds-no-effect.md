# 178. The graph is three modules, and preparation holds no effect

- **Status**: accepted
- **Date**: 2026-12-23
- **Effort**: [#2888](https://github.com/mstarks01/katra/issues/2888), with the
  maintainer's rulings on
  [#766](https://github.com/mstarks01/katra/issues/766#issuecomment-8004994177) and
  [#776](https://github.com/mstarks01/katra/issues/776#issuecomment-8005080863)
- **Relates to**: [ADR 0174](0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md),
  which sets the deadline of a job again in `prepare`
- **Amended by**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  under which `katra.preparation` reads the records and is on the list of
  modules that migrate to the typed graph API, and `katra.graph` stays inside
  the boundary as a writer; [#2986](https://github.com/mstarks01/katra/issues/2986),
  by the maintainer's ruling of 2026-12-26, under which `prepare_analysis`
  projects the catalog and writes the projected model, and
  `derive_preparation` reads the typed graph and no record

## Context

`katra.graph` held the state keys, the node functions, the callbacks, the
report assembly and the topology in 4,740 lines. Two parts of it did not need
the rest.

- **The state.** A node wrote a structured value under a string key, and no
  tool knew the type of the value. `mypy` passed the text `"no"` under
  `accepted`.
- **The preparation.** `prepare_analysis` computed what the lane agents read,
  and in the same body it wrote the session, moved the deadline of the job and
  chose the routes. An edit of a prompt, of the schedule or of the state had to
  respect the order of the other two.

## Decision

**The graph is three modules.** The two new modules import nothing from
`katra.graph`.

| Module | What it holds |
| --- | --- |
| `katra.graph_state` | The state keys, `SessionState`, `GraphKeys`, and the names of the lanes and the framework nodes |
| `katra.preparation` | `derive_preparation`, the inputs of each lane, and the text of the model that an agent reads |
| `katra.graph` | The node functions, the callbacks, the report assembly and `build_pipeline` |

**The rest of `katra.graph` stays in one module.** A new node changes its
function, its callback and its edge together, and the assembly reads the keys
that the nodes write. A division there puts one edit in two files.

**`derive_preparation` computes, and `prepare_analysis` holds the effects.**
`derive_preparation` takes one `PreparationInputs` and the options, and
returns one `Preparation`. It takes no session and no deadline.
`prepare_analysis` does these steps in order:

1. It reads the session and resolves the assertion catalog.
2. It checks the options of each framework.
3. It projects the catalog into the validated model, once for the job, and
   builds the `PreparationInputs` (`preparation_inputs` in `katra.graph`).
4. It calls `derive_preparation`.
5. It moves the deadline of the job.
6. It writes the session. The projected model is the first write of this
   step.
7. It returns the routes.

> **Amended by [#2986](https://github.com/mstarks01/katra/issues/2986).** By
> the maintainer's ruling of 2026-12-26, **the projection and the write of the
> projected model are in the writer `prepare_analysis`**, which is in the
> boundary of ADR 0179. The reason is that ADR 0184 puts each write of the
> record in the boundary. `PreparationInputs` holds the model that the session
> holds after the projection, the typed graph of the job, its Evidence
> Catalog, and, where the job has a catalog, the typed graph with no catalog
> and the two counts of the record: the rows of the catalog and the refused
> rows. `derive_preparation` reads these and the typed graph only, and it
> reads no record. The typed graph API gives out no System Model.

The reason is that a change of what an agent reads does not touch the schedule
or the session, and a change of the schedule does not touch the derivation. A
new parked value still edits three places: its key in `katra.graph_state`, its
field in `Preparation` and its write in `prepare_analysis`. That a test needs
no session is a result, not the reason.

**The validity gate has the same division.** `judge_extraction` in
`katra.extraction_gate` computes what the gate makes of an answer, and
`validate_extraction` keeps the first pass, writes the session and routes. The
first pass is written before the gate runs, so a gate that raises leaves the
emission in the session. `katra.extraction_gate` also imports nothing from
`katra.graph`.

**A structured state key carries the type of its value**
(`katra.graph_state.StateKey`), so `mypy` refuses a write of another type. The
key is a string and the session stays a flat mapping. `Preparation` has typed
fields, and not a mapping of keys to values, so that `prepare_analysis` writes
each value through its key and the type check holds.

**One typed value for each framework stays deferred.** It would replace the
structured keys of a framework with one object, and so change the contract of
the session that the eval harness reads. Raise it again when a fourth key that
records the progress of the critic round joins `accepted`, `first_review` and
`repairable`. `quotes_checked` is not such a key: the fan-in writes it, and it
records a fact about the quote check.

## Consequences

- The tests of `prepare_analysis` hold the effects. The deadline is one of
  them: `test_prepare_sets_the_deadline_from_the_lane_waves_of_its_model` fails
  where the call is gone, and no test of `derive_preparation` can see that.
- The deadline moves after the derivation, which took 0.06 s in the median and
  less than 0.3 s at most over the corpus. For two synthetic models at the size
  limit, the whole node took at most 0.62 s in single runs. The deadline of the
  admission applies until the change, and each lane call starts after it.
- Refused options stop the job before the derivation, so the session does not
  hold a projected model then.
- The modules do not make an import faster. The package `katra` loads the app,
  so `import katra.graph_state` loads `katra.graph` too.
- The eval harness reads a structured key of a finished run through its
  `StateKey`, so `mypy` checks the type of those reads. A copy of the state into
  an archive stays raw: `run_heads` over `ARCHIVED_STATE`, and `emitted_state`.
- The code that seeds a run writes a structured key through `StateKey.entry`, so
  `mypy` checks the type of the value. A run starts from a plain mapping, and a
  caller of `GraphExecutor.run` can still give one that nothing checks in
  `extra_state`.

**What reopens this decision:**

- Most of the changes to the preparation since this ADR, over at least five,
  edit both `derive_preparation` and `prepare_analysis`. Then the division costs
  more than it gives.
- A caller other than the graph and `lane-replay --prepare-today`, which runs
  the whole node, needs an effect that only `prepare_analysis` holds.
- The trigger above for one typed value for each framework.
