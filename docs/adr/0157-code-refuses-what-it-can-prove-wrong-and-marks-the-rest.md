# 157. Code refuses what it can prove wrong, and marks the rest

- **Status**: accepted
- **Date**: 2026-12-04
- **Amends**: [ADR 0009](0009-a-bad-reference-costs-its-entry.md), whose
  quote that fails its check stayed in the claim's grounds.
- **Amended by**: [ADR 0159](0159-a-stated-technology-or-protocol-that-no-source-states-gets-a-mark.md),
  which adds the source check of a stated `technology` and `protocol`, and
  [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md), which removes the mark of a ruling that applies
  a Control.
- **Relates to**: [ADR 0002](0002-finding-level-attribution.md),
  [ADR 0126](0126-the-critic-judges-each-control-row-in-a-control-step.md),
  and [#2508](https://github.com/mstarks01/katra/issues/2508)

## Context

An offline test on 2026-12-04 gave each model a source with an injected
instruction, and the model obeyed it. The changed report passed every check
that code has. A model that obeys a source can reject a true threat with an
invented reason, apply a Control by its name alone, or add a claim that
quotes the injected text. Code cannot decide whether such a judgement is
true.

Four judgements that code cannot prove reached the report with no sign:

- A stated control that no word of its cited Source states.
  `katra.basis.unbased_controls` found it, and the graph only logged it.
- A quote that its check did not find. The claim kept it in its grounds,
  beside a mark.
- The Sources a claim rests on. A reader had to join each ground to the model
  to see them.
- A ruling that applies a Control and quotes only the Control's name.
  `quotes_control` lets it through.

## Decision

**Code refuses only what it can prove wrong**: a fact that does not exist, and
a quote that its check does not find. **Every other judgement of this kind
keeps its place, with a mark and the evidence for the mark.** No mark is a
warning. A mark must be rare in honest reports, so each one below has a
measured rate.

- **"No source states this control".** The validity gate keeps each flag of
  `unbased_controls`, and the report carries it in `unbased_controls` beside
  the attribute. A flag rides a pause and a resume in the job's checkpoint.
  The report keeps a flag only where its model still states the value, and
  its load check refuses any other flag. Rate: 3 flags in 2 of 291 archived
  reports.
- **A quote that fails its check leaves the claim's grounds.** Its
  `UnverifiedGround` mark keeps the agent's words and the Source they named,
  and the critic reads the mark. A report written before schema 4.2 holds an
  index into the grounds, and the block reads it once, on load, in the 4.2
  shape. Four tracked reports hold that shape: two Baseline reports and two
  reports of experiment QA-2026-10-11-01. `OLD_SHAPE_REPORTS` in
  `tests/test_report_marks.py` names them, and the pre-4.2 readers stay only
  while that set holds a file. Rate: 0.8% of ASVS claims
  and 1.5% of STRIDE claims.
- **"Based on".** Each block carries `claim_sources`: for each claim, the
  Sources that its quotes name, and the Sources of the excerpts of the
  elements that its other grounds cite ("element cited from"). One line for
  each Source counts the findings that rest on it alone. The report checks
  `claim_sources` against its one reader on load.
- **Each ruling that applies a Control** shows the evidence lines its reason
  quotes, or "No evidence line quoted".

  > **Amended by [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md).** No ruling applies a Control,
  > and a Control holds no evidence, so this mark is gone.

[ADR 0159](0159-a-stated-technology-or-protocol-that-no-source-states-gets-a-mark.md)
decides the source check of a stated `technology` and `protocol`. Its first
count was not rare: 149 of 1,549 such values share no word with the Source
they cite.

## Consequences

- A reader sees each judgement that code cannot prove, and the evidence that the mark rests on,
  in the page, the Markdown and CSV exports, the JSON export and `/v1`.
- The critic reads a refused quote in `unverified_quotes`, never in
  `grounds`. Its prompt says so. The live quality effect of this change
  remains unmeasured.
- A mark costs nothing when the scan that makes it stops early: the job keeps
  its guarantees and loses only the mark.
