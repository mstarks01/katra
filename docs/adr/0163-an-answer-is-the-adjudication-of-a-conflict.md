# 163. An answer is the adjudication of a conflict

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: the image-upload map [#2573](https://github.com/mstarks01/katra/issues/2573),
  ticket [#2570](https://github.com/mstarks01/katra/issues/2570)
- **Relates to**: [ADR 0036](0036-a-settled-assertion-is-evidence-a-lane-may-cite.md),
  whose settled rows a lane may cite;
  [ADR 0048](0048-a-paused-job-ranks-its-open-facts-before-any-finding.md),
  whose Early Questions this ranks;
  [ADR 0162](0162-a-confirmed-image-reading-is-a-typed-field-of-its-source.md),
  whose zone conflicts this asks about
- **Amended by**: [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  and the rulings of 2026-12-27 on
  [#3033](https://github.com/mstarks01/katra/issues/3033), under which an
  answer moves a row of a `CROSS_CONFLICTS` pair that disagrees with it to the
  list of superseded rows of the catalog, and does not remove it
- **Amended by**: [#3091](https://github.com/mstarks01/katra/issues/3091), by
  the maintainer's ruling of 2026-12-28, under which an answer to an attribute
  supersedes no row through a `CROSS_CONFLICTS` pair
- **Amended by**: [#3123](https://github.com/mstarks01/katra/issues/3123),
  section 4, under which a set of answers applies in whole or not at all

## Context

An answer to a question that the service asks settles the fact, even against
the Sources (#1225). `project()` lets an answer row set the graph attribute.
`conflicts()` does not read the `origin` of a row. So when two Sources
disagree and the person answers, the graph takes the answer, but `settled()`
drops the whole group, the answer included. The evidence catalog then lists
the fact as disputed, and the report can ask the person the same question
again.

## Decision

**An answer row is the adjudication of a conflict.** A group that holds an
answer row that can set the value (valued, admissible, no scope) is not a
conflict. `settled()` returns the answer row and each Source row that agrees
with it. A Source row that disagrees stays in the catalog and is not settled.
The rule lives in `conflicts()` and `settled()`, its one reader, and applies
to every predicate.

**A conflict question is an ordinary Early Question.** The question on the
open fact carries a `conflict` field that lists each value, its Source and its
quote. Its choices are the values, then the field's closed set, then the
own-words note; a scope goes in the note. In each framework's turn, a conflict
question comes before each field question with no conflict.

**A conflict question passes the floor and needs no prior rate.** The person
settles the conflict before the analysis, so the list asks it for each
framework the job runs, a data store's zone and an ASVS job included, whatever
its score. It gives the effect of each rule that reads its fact, or, where no
rule reads it, the sentence "An answer settles which value the analysis
reads." It takes its place under the limits as each field question does, and
field questions have no limit (ADR 0088).

**An answer settles both sides of a `CROSS_CONFLICTS` pair.** The answer
removes each disagreeing row of both predicates, so the conflict does not come
back in a later run. A part row of a question kind removes nothing (ADR 0125).

> **Amended by [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
> section 5.** By the rulings of 2026-12-27 on
> [#3033](https://github.com/mstarks01/katra/issues/3033), the answer removes
> no row. `fact_writes.fact_rows` moves each disagreeing row of a Source of
> both predicates to `AssertionCatalog.superseded`, with its value. A row in
> that list settles nothing, so the conflict does not come back in a later run.
> A part row of a question kind supersedes no row of the paired predicate.
>
> **Amended by [#3091](https://github.com/mstarks01/katra/issues/3091), finding
> G02.** This rule holds for an assertion answer. An answer to an attribute
> supersedes only rows behind that attribute (ADR 0180, section 5), and no row
> through a `CROSS_CONFLICTS` pair. For example, the answer "none" to
> `authentication` keeps a row that says that a second factor is required,
> because `mfa-requirement` projects into no attribute. Where a row also states
> `authentication-mechanism` as `absent`, that row agrees with the answer and
> stays too, so the two conflicts of the pair, one for each predicate, stay
> open. The maintainer accepted this on 2026-12-28.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123),
> section 4, on 2026-12-29.** An answer that adjudicates a conflict applies
> with every other answer of its set, or none of them applies. The service
> refuses a set in which the gate would remove one row of an answer, so the
> rows of a conflict never leave the entries without the answer that settles
> them (ADR 0180, section 5).

**Where no rows compare the Sources, the page shows no values.** With
`KATRA_ASSERTIONS` off, no code knows that the Sources disagree. A zone
question about an element that a confirmed reading places then leaves out the
sentence "Your sources state this differently." and the values. It shows the
question and the note "This deployment does not compare sources, so their
values are not shown." It is an ordinary question: it keeps its place and the
floor applies.

## Consequences

- A lane cites the answer where it cited nothing before, so the reports of
  answered jobs change. A replay over `evals/emissions/` runs before the merge.
- A conflict question departs from the per-choice order of
  `QA-2026-09-26-03-E33`, and no run measures that change.

## Considered options

- **The answer settles the graph only.** Rejected: the person answers the same
  question twice.
- **A separate conflict question kind.** Rejected: one fact would have two
  questions, and their answers could disagree.
- **A "both true in different scopes" choice.** Rejected: a zone holds one
  value, and no reader of the graph takes a scoped zone.
