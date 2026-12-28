# 41. An unchecked assertion informs, and a rejected one supports nothing

- **Status**: accepted
- **Date**: 2026-09-23
- **Effort**: [#926](https://github.com/mstarks01/katra/issues/926), the
  owner's decision on the support gate: option (iii), with corrections
- **Amends**: [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md)
  (projection version 5) and
  [ADR 0036](0036-a-settled-assertion-is-evidence-a-lane-may-cite.md) (the
  gloss of a cited row)
- **Amended by**: [#3091](https://github.com/mstarks01/katra/issues/3091), finding
  G07, on 2026-12-28, under which a review closes a lead only with the value
  and the scope that it supports
- **Evidence**: `run.py falsify`'s production-path table, and
  `tests/test_release_blockers.py`

> **No tool applies a person's review now** (2026-12-22). Nobody reviews the
> facts of a report, and the repository held no frozen population and no review
> result. So the commands that froze a population and recomputed a report after
> a review are gone. The decision below stays. The projection and the Evidence
> Catalog still use no rejected row, and `tests/test_release_blockers.py` holds
> that rule. A future review of facts must include the steps of decisions 2 and
> 5: freeze the population before the first assessment, recompute the
> projection and the evidence, withdraw each finding whose grounds no longer
> resolve, and name each lead that the review opens again.

## Context

No deterministic reader can tell a well-quoted wrong fact from a true one.
Driven through analysis preparation, six of #925's corruptions reached a lane
with nobody reviewing them. Four of those also silenced a lead the job would
otherwise have offered: a copied control closed the webhook's open question,
and a signature or destination check answered with a connection control closed
the flow's authentication question. A rule requiring zero wrong facts in an
unreviewed job could never pass. A rule requiring nothing let the audit's
defect through.

## Decision

**Two guarantees, one per review state. Each is about what the job does with
a row's review state, not about whether the row is true, so no truth detector
is needed to keep either.**

1. **Unreviewed: an unchecked assertion informs conditional analysis and
   never closes a lead.** Where an attribute reads as a lead (never stated, or
   stated absent), a projection from rows nobody marked `supported` never
   writes the control. Over an attribute nobody stated, it writes a qualified
   `unknown` naming the value, and the row is cited as itself, glossed
   `unchecked`. Over a stated absence, the absence stays and the row states
   the opposite, so the graph contradicts the row: the Evidence Catalog
   offers the row as an open question and the absence as no fact, as it does
   for two rows beside one absence (#2307 N3). A stated absence over an
   unknown still writes, because an absence is itself a lead.

   > **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091),
   > finding G07, on 2026-12-28.** A `supported` row lifts the guard only where
   > it is a row that makes the projected value. A `supported` row of `unknown`
   > lifts nothing. A `supported` row of another scope, or of a value that
   > cannot hold beside the first, makes the projection write a qualified
   > `unknown`. Two values that can both hold write nothing. The typed graph API
   > reports the status `guarded` where the guard stops a value.
2. **Reviewed: no reviewer-rejected fact reaches analysis.** A row marked
   `unsupported` or `unresolved` is in neither the evidence nor any attribute.
   `admissible` in `katra.assertions` is the one reader of this rule: the
   projection and the evidence both ask it, so a rejected row supplies no
   attribute and no evidence. No tool applies a review to a finished report.
   The note above names the steps that such a tool must take. The promise is
   **not "no wrong fact"**, because a review can miss one.
3. **The critical falsification probes are release blockers**, tested through
   `prepare_analysis` with every framework package selected, not through a
   validator's warning. The unreviewed guarantee fails the four probes above
   with the rule switched off.
4. **The report discloses its review state** in the envelope's disclaimer:
   how many assertions were checked, rejected and unchecked. Disclosure is
   required and is not sufficient.
5. **Promotion needs all of it**: both guarantees (`critical-fixtures`),
   reviewed semantic accuracy over a population frozen before review, required
   fact recall, and the report-quality gates.

## Consequences

**An unchecked fact can no longer turn a question into a control, and that
has a measured price.** Against the 103 archived catalogs on their blessed
models, no projection falls in this case. Against extracted graphs it does.
The measurement paired every archived proposal with every archived
extracted graph of its case, 1,500 pairs, the pairing `run.py bind` makes. It
projected each catalog twice, with the guard on and off. 602 of the pairs are
over a graph today's gate refuses. No job projects onto such a graph, so the
guard costs nothing there, although it fires 78 times on them. Over the other
898 pairs:

- **44 values are held back**: 38 exposures and 6 zone placements, and the
  blessed model agrees with each one. Each reaches the lane as a cited,
  unchecked row beside an open question instead of as the attribute. A zone
  left `unknown` also leaves its crossings undecided (ADR 0039): decided
  crossings fall from 1,114 to 1,102.
- **18 are corrections.** Extraction read a flow's authentication as `none`,
  an unchecked row stated a mechanism, and the blessed model reads `unknown`.
  At the measurement, the guard wrote the qualified `unknown`. Without the
  guard, the projected model failed the gate, every projection of the pair
  was dropped, and `none` stood. Decision 1 as amended for #2307 N3 leaves the `none` under the
  guard too, so these 18 now differ only in the gate: in both cases the
  Evidence Catalog offers the row as an open question.
- **Candidates:** 47 are lost, all from three STRIDE rules that read a stated
  exposure or zone, and 31 are gained. One must-find loses every candidate
  that led to it: in case 09, a customer sends the web API the catalogue
  operations, in 11 pairs. The match is by lane and a shared element, so this
  is an upper bound, and the lane still reads the exposure lead and the cited
  row.

A ceiling of one must-find in one case is inside the corpus spread of 3.37
must-finds (`evals/TUNING.md`), so this cost gets no paid run: a sweep could
not tell it from the spread between runs.

That is the contract working as decided: a correct unchecked fact is shown
with its uncertainty rather than settled. If the cost to placement is judged
too high, the remedy is a review, not an exception in the rule.

**The facts-first route takes no exception either.** Its resolver writes no
zone: every component enters at `unknown`, and a placement fact is a catalog
row that the same projection reads. So an unchecked placement leaves the zone
open and is cited to the lane, on both routes. Against the archive this moves
no figure: `run.py replay`, `run.py oracle` and `run.py bottleneck` give the
same output before and after the change.

**A reviewed report is recomputed, not rewritten.** A report checks every
ground on load, so the reassessment is a record beside the report. A finding
the rejected row suppressed was never written, and only a re-analysis of the
reopened leads can recover it.
