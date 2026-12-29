# 79. A new analysis can carry an earlier job's answers

- **Status**: accepted
- **Date**: 2026-10-12
- **Relates to**: [ADR 0072](0072-a-paused-job-s-description-can-be-amended.md),
  whose carried answers this reuses;
  [ADR 0065](0065-a-job-record-splits-into-rows-and-two-objects.md), whose
  durable store will keep the earlier jobs this reads
- **Amended by**: [#1672](https://github.com/mstarks01/katra/issues/1672),
  under which the carried answers survive a restart where
  `KATRA_JOB_STORE` is `sql`
- **Amended by**: [ADR 0116](0116-an-owner-maps-a-carried-answer-s-element-to-a-new-one.md),
  where the owner maps a carried answer's element to an element of the new
  model under another name
- **Amended by**: [#2435](https://github.com/mstarks01/katra/issues/2435),
  by a ruling of the maintainer
- **Amended by**: [ADR 0182](0182-a-package-enters-by-a-code-edit-and-a-job-shows-a-model-only-what-it-selects.md),
  under which a carried answer outside the selection of the new job is set
  aside and kept, and reaches no prompt, no rule and no question of that job.
  The questions of the new job decide this, and
  `tests/test_reuse_answers.py` holds it
- **Amended by**: [#3123](https://github.com/mstarks01/katra/issues/3123),
  by a ruling of the maintainer of 2026-12-29, under which the facts of the
  Controls of the earlier job stay out

## Context

An owner who analyses the same system again, or a second system that shares
its platform, answers the same questions again. An amendment already carries a
paused job's answers to the job it starts, and that job's own questions take
each answer they still ask (ADR 0072). Nothing let a new submission do the
same.

## Decision

**A submission can name one earlier job of its owner, and the new job carries
every answer that job holds.** `POST /v1/jobs` takes `answers_from`, and the
first-run app's `/analyze` takes the same field. `JobRecord.held_answers` is the
one reader of what a job holds: a final report's corrections over a report's
draft, the draft over the answers its run read or its pause saved, and those
over what it carried. The new job keeps them in `JobRecord.carried`, apart
from its own answers, so its extraction and its catalog pass never read them.

> **Amended by [#3123](https://github.com/mstarks01/katra/issues/3123).** By a
> ruling of the maintainer of 2026-12-29, the new job carries only what the
> submitter answered, and no fact that a Control of the earlier job wrote. Where
> one answer holds an own part and a part of a Control, only the own part comes.
> Where the submitter gave the same value as the Control, the rule of
> [ADR 0125](0125-a-control-fills-only-an-open-fact.md) decides
> (`AnswerSet.own`). The new job asks for each such fact that its own Controls
> do not state.
>
> A Resumed Job holds the facts of its Controls among its answers, and no
> carried answer that a Control kept out. So `JobAnswers` reads the job that it
> resumed, and the new job carries both the equal answer that the submitter gave
> and the carried answer that a Control kept out. An own answer that started a job
> stays own where a draft or a correction then changes it to the answer of the
> Control. Where the job that it resumed is deleted, an equal answer counts as
> that of the Control, and each carried answer that a Control kept out is lost,
> also where the two differ. A job that holds only facts of Controls holds
> no answer, so the service refuses it as the rules below say.

> **Amended by [#2435](https://github.com/mstarks01/katra/issues/2435).** By a
> ruling of the maintainer, `POST /v1/jobs` refuses `answers_from` with `422`,
> because a Machine Account's job asks no questions and carries no answers (ADR
> 0146). Only the web app's `/analyze` takes the field.

**The new job's own questions decide which answers it takes.** Each carried
answer passes the new job's answer check, as an amendment's carried answer
does. An answer about an element the new model does not have, or about a fact
it states, is dropped, and the questions route lists it in `carried_dropped`.
An answer names an element by its ID, and an ID follows the element's name, so
an answer carries where the new description gives the element the same name.

> **Amended by [ADR 0116](0116-an-owner-maps-a-carried-answer-s-element-to-a-new-one.md).**
> The owner can map an element the new description names differently, and
> the answer carries to the element named.

**The rules are fail-closed.** Another owner's job reads as missing (`404`). A
submission without `questions` is refused, because a job that does not pause
never reads what it carries. A job that holds no answer is refused, and so is
a set over the held limits.

**The owner names one job.** The service does not merge the latest answer to
each question over every earlier job. One job is simpler to state, and it
needs no rule for two jobs that disagree.

## Consequences

The earlier job does not change: nothing locks it, and it can be answered,
followed up or deleted as before. The new job does not carry skips, as an
amended job does not.

Jobs are held in memory, so an owner can carry only from a job of the same
server session. A durable job store (ADR 0065) extends this to every job the
store keeps, with no change to the rule.

> **Amended by [#1672](https://github.com/mstarks01/katra/issues/1672).**
> The job store holds the jobs. Where `KATRA_JOB_STORE` is `sql`, an owner
> can carry from every job the store keeps, and the carried answers survive a
> restart.

## Evidence

`tests/test_reuse_answers.py` (what a job holds, the owner check, the
refusals, an answer taken and an answer dropped), the carried set of a new
submission in `tests/test_job_answers.py`, the `/analyze` tests in
`tests/test_webapp.py`, the submit test in `tests/test_webapp_questions.py`
and `test_a_new_analysis_reuses_the_answers_of_an_earlier_one` in
`tests/test_browser.py`. `TestTheFacts` in `tests/test_webapp_controls.py` holds
the rule for the facts of the Controls.
