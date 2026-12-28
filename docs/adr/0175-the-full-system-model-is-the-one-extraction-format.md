# 175. The full System Model is the one extraction format

- **Status**: accepted
- **Date**: 2026-12-22
- **Effort**: [#938](https://github.com/mstarks01/katra/issues/938)
- **Supersedes**: [ADR 0035](0035-the-compact-transport-promotes-on-a-predeclared-gate.md)
- **Amends**: [ADR 0089](0089-a-mistyped-flow-endpoint-follows-the-one-element-with-its-slug.md),
  [ADR 0096](0096-a-name-with-no-slug-is-refused-on-both-routes.md),
  [ADR 0134](0134-a-control-carries-its-state.md),
  [ADR 0173](0173-code-builds-the-model-of-a-job-whose-sources-are-diagrams.md) and
  [ADR 0174](0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md),
  each on what it states about the compact route
- **Relates to**: [ADR 0076](0076-the-graph-first-route-is-the-one-extraction-route.md),
  which keeps one extraction order, and
  [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md)
- **Amended by**: item 5 of [#3033](https://github.com/mstarks01/katra/issues/3033),
  under which Report schema 4.11 removes the value `compact-v4` of
  `execution.extraction_format`; and
  [#3092](https://github.com/mstarks01/katra/issues/3092), which
  removes the sentence of `prompts/repair.md` on a compact extraction
- **Evidence**: the comments on #938, and the ten stored sweeps of
  2026-09-16 that ADR 0035 reads as its fourth application

## Context

The compact extraction route asked `extract` for a wire form with a short
`ref` in place of each element ID. Code expanded the answer into the System
Model before the validity gate. `KATRA_COMPACT_EXTRACTION` turned the route
on, and it was off by default. ADR 0035 fixed the gate that the route had to
pass, and no version of the route passed it.

The last version, `compact-v4`, saved **3.7%** of the visible output tokens of
`extract`: 79 tokens for each extraction, over 65 extractions of the 13 cases
on `openai/gpt-5.6-luna`. Its instruction and its schema added **491** input
tokens to the same call.

The two amounts almost cancel. At the list price of `gemini-3.8-flash`
($0.75 for one million input tokens, $3.75 for one million output tokens), the
79 output tokens cost $0.0003. The 491 input tokens cost $0.0004, or less than
$0.0001 where the vendor serves them from its prompt cache. So the net result
for each extraction is between a loss of $0.0001 and a saving of $0.0003.

- **Quality.** The six quality margins of ADR 0035 passed for `compact-v4`.
  Its one failure was the per-case veto, on case 10. That veto was sized on
  the same run, so the failure is weak evidence. Quality is not the reason of
  this decision.
- **Speed.** No run measured the latency of the route.

## Decision

**`extract` writes the full System Model, and no setting changes that**, by
the maintainer's ruling of 2026-12-22. A second path that reads model output
is not worth $0.0003 for each extraction. The compact schema, its adapter, its
prompt and its setting are not in the tree. Its route from `validate` to
`reject` and the script that applied the gate of ADR 0035 are gone too.

Two things stay, each for one reason:

- **One sentence of `prompts/repair.md`**, which says that a compact
  extraction is expanded before the repair. Each byte of that prompt is in the
  instruction digest of an **Execution Identity**, so an edit of it makes each
  certified run uncertified. The next change of that prompt removes the
  sentence.

  > **Amended by [#3092](https://github.com/mstarks01/katra/issues/3092).**
  > That change removed the sentence.

- **The name `KATRA_COMPACT_EXTRACTION` in `RETIRED_EXPERIMENTS`**
  (`katra.settings_variables`). A job store can hold a row for it.

> **Amended by item 5 of [#3033](https://github.com/mstarks01/katra/issues/3033).**
> Report schema 4.11 removes the value `compact-v4` of
> `execution.extraction_format` ([Report Schema](../Report-Schema.md)). The
> service writes `full` or `null`, and a stored 4.10 job record gets `409`
> `UnreadableSchema`.

**A deployment that sets the variable starts, and runs the full format.** The
service ignores the variable in the process environment, as
[Configuration](../Configuration.md#optional-passes) states for each retired
experiment flag. It ignores a stored row in the same way, and the Settings page
lists the row with a button that removes it. Each other stored row that the
service does not read still stops the build (ADR 0153).

## Considered options

- **Keep the route, off.** Rejected: each change of an element class, of the
  sections of ADR 0174 and of the validity gate had to answer for two forms.
- **Refuse a stored row of the retired setting, as each other unknown row.**
  Rejected: the web app then answers "not ready" until an administrator
  removes the row, for a setting that no longer changes a result.
- **Delete the stored row with a migration.** Rejected: a migration changes
  the table structure only, and the service starts no migration on
  PostgreSQL, so each operator would run one for a row that few stores hold.
- **Build evidence pooling, the third stage of #938.** Rejected: nothing
  priced it, and it needs the same second path.

## Consequences

- The instructions, the schemas, the instruction digest and the fingerprint of
  each node on the full format do not change, so each blessed fingerprint and
  each Baseline stays valid.
- `evals/experiments/` keeps the measurements.
- `duplicate-ref` is not in the set of validation issue codes. No stored job
  can hold it. A rejection carried the issues of the second gate, which read a
  full model, or only `schema` issues where the answer was no compact model.
