# 54. A report offers one follow-up

- **Status**: accepted
- **Date**: 2026-09-30
- **Effort**: [#1289](https://github.com/mstarks01/katra/issues/1289)
- **Supersedes**: the limit of three rounds in
  [ADR 0052](0052-the-answer-rounds-end.md). Its rule that a fact answered
  once is not asked again stands.
- **Amended by**: [ADR 0078](0078-a-paused-job-asks-one-adaptive-list.md),
  which replaces the rounds before the analysis with one list
- **Relates to**: [ADR 0053](0053-a-paused-job-asks-in-bounded-rounds.md)
- **Evidence**: `QA-2026-09-26-03-E22` in `evals/experiments/`
- **Amended by**: [#2435](https://github.com/mstarks01/katra/issues/2435),
  by a ruling of the maintainer
- **Amended by**: [#3182](https://github.com/mstarks01/katra/issues/3182),
  by the maintainer's rulings of 2026-12-31, under which a finished assessment
  takes another framework apart from this limit

## Context

A job lineage took up to three rounds of answers, counted across the start of
the analysis and each report. So a submitter could meet questions at the
pause, then on a report, then on another, and nothing said how many to
expect. Each report round runs the whole analysis again.

## Decision

**A report offers one follow-up.** The report lists every open fact its
conditional findings wait on, so one follow-up can answer them all. Answering
it runs the analysis once more, and the report that run writes is final: it
asks nothing and admits no answer. `Resumption.follow_up` records that a job
came from a report's answers, and `QuestionSet.final` reads it.

**A final report takes corrections, and runs nothing.** "Final" means the
planned workflow ended, not that every answer was right. The owner of a final
report can change an answer its run read, or take it back to "I don't know".
The correction is kept beside the report, apart from the answers the run read
(`JobRecord.corrections`), and the report marks each
finding that rests on a corrected fact: one that quotes the answer's value or
detail in the fact's line of the answers Source or in a line a Control wrote
the fact on, grounds on the same
element's attribute or on a row the fact's answer wrote, or waits on the fact
(`report_conditions.corrected_findings`). The analysis does not run again. A report
that is not final still has its follow-up, which takes a changed answer, so
only a final report takes corrections (#1289). A rerun after a final report,
as a separate action with its cost shown and accepted, is not built.

A lineage therefore runs the analysis at most twice: once when it starts and
once for the follow-up. The rounds at the pause run no model.

**The analysis of an added framework does not count against this limit**, by
the maintainer's rulings of 2026-12-31 on
[#3182](https://github.com/mstarks01/katra/issues/3182). The owner of a finished
report can start the analysis of a framework that its job did not select. The
service then starts a **Linked Job**: a new job that selects only that framework,
names the finished job as its parent, and has its own report.
`JobRecord.adds` names the framework. These rules apply:

- The Linked Job runs the lanes and the critic of its framework over the stored
  record. It runs no extraction, no assertion pass and no other framework.
- It reads the Sources only for each Capability key that its framework reads,
  that no reader of the assessment was asked for, and that the assessment holds
  nothing about (`Resumption.unread`). So it changes no fact of the
  assessment, and no requirement that a **Framework View** shows as decided. The
  reader gets the Sources without the answers of the owner, because code drops
  each row that quotes an answer.
- It reads the answers of the assessment: a correction over the draft over the
  answers that the report read. It asks none of them again. It sets aside an
  answer that states a Capability that its framework does not read, and
  keeps it (ADR 0182, rules 4 and 6).
- It does not lock its parent. The parent can be final, or its follow-up can be
  open or used. Where a follow-up has a report, the Linked Job starts from that
  report, whichever report the owner opened, because it holds the later answers.
  While the follow-up runs, the service refuses the start: its answers are not in
  a report yet. A deleted follow-up leaves no answer, and the Linked Job starts from
  the report before it.
- The report of the Linked Job offers one follow-up under the rule above, and the
  report of that follow-up is final. The follow-up keeps the framework of the
  Linked Job.
- An assessment takes one Linked Job for each framework. One that ended with no
  report does not count. A deleted one with a report counts, so a delete
  gives no second start. The delete that makes room for a new analysis
  counts too.
- Another framework starts from the report of the first analysis and not from a
  Linked Job, which holds only the facts that its own framework reads.

**The service refuses the start in two cases that the facts decide.** The
**Precondition** of the framework is refuted: its lanes would not run. Or the
assessment ran no assertion pass, and the framework reads a predicate. An
assertion pass in the Linked Job would give it a catalog that the first report
does not hold, so the two reports would rest on different facts. The owner then
submits the description again with the framework selected. An undecidable
Precondition does not refuse the start, because the report of the Linked Job asks
the fact that decides it.

**A deployment that requires certification refuses a start that needs a new
reading.** The instruction digest of that graph differs from each graph that a
sweep runs, so no manifest covers it. The gate would withhold the report after
the model calls. A Linked Job that reads no Source has the graph of a Resumed
Job, and a manifest can cover it.

**The follow-up must add information.** A submission whose every answer is
"I don't know", or repeats an earlier answer, is refused, and the follow-up is
still available. Only a new or moved link, or an answer whose known content
changes, counts. Without this, one uninformed submission used the only rerun
on a run that read nothing new (#1289).

**The follow-up is optional and says so.** The report shows it as a closed
section: how many questions, how many conditional findings wait on them, and
that answering runs the analysis once more. Each question says why it is
there. "You skipped this before the analysis" marks a question the pause
showed and got no answer to, from `JobRecord.shown_early`. "New from the
analysis" marks one that the findings' evidence raised. The reviewer's own
questions are headed apart, because they can change from run to run. A
question no conditional finding waits on comes last, in a closed section of
its own, because its answer cannot move a finding of this report (#1289).

**The form and the pause page state the whole plan**: facts, free and in
rounds; the analysis; and one optional follow-up.

## Why one

In E22, after E15's answers, 15 of the 16 questions that a follow-up report
newly asked came from the reviewer alone, and the reviewer's run-to-run
variation is as large. The questions from the findings' evidence were the
same in every run. So a second follow-up would mostly answer the reviewer's
sampling.

## Consequences

A final report still lists its open facts under its conditional findings, so
nothing a reader needs is hidden. A submitter who wants the analysis to read a
correction submits the description again.

`/v1` reads whether a report is final from the job's resumption, which the
job envelope leaves out for its weight, so the finished job's question routes
read it by name (`JobStore.resumption`). Until they did, `/v1` read every
report as not final and admitted a second follow-up.

> **Amended by [#2435](https://github.com/mstarks01/katra/issues/2435).** By a
> ruling of the maintainer, `/v1` has no question routes and no `/changes`
> route (ADR 0146). The web app's routes read the resumption by name.

E22 is one case, five runs an arm, and three answers. The equal-effort paid
run on #1289 would measure a second follow-up directly.
