# 125. A Control fills only an open fact

- **Status**: accepted
- **Date**: 2026-11-03
- **Effort**: [#2116](https://github.com/mstarks01/katra/issues/2116), on the
  Controls map [#2111](https://github.com/mstarks01/katra/issues/2111)
- **Amends**: [ADR 0123](0123-a-control-writes-facts-and-names-the-units-the-critic-judges.md),
  on when the owner confirms a match
- **Relates to**: [ADR 0079](0079-a-new-analysis-can-carry-an-earlier-job-s-answers.md),
  which lays carried answers under own answers;
  [ADR 0082](0082-a-platform-default-that-cannot-be-disabled-is-recorded.md) and
  [ADR 0083](0083-a-vendor-default-is-asked-and-a-protocol-definition-is-recorded.md),
  whose stated defaults stand
- **Amended by**: [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  section 5, by the maintainer's ruling of 2026-12-29, under which the service
  refuses an own answer that contradicts a fact that a Control gives to another
  question

## Context

Three writers can reach one fact on one element: the extraction, a carried
answer and the owner's own answer. `open_attribute` is the one reader of "may
this fact be written" for an answer, and a stated value stands, "none"
included, as does a protocol default's value. A Control adds a fourth writer
(ADR 0123), and two Controls can write one fact.

## Decision

**A Control fills only an open fact, through `open_attribute`.** A stated
value stands. A Control's fact on a stated attribute is recorded as `stated`,
with the stated value beside it, and is not written. A `stated` fact never
blocks: the Control applies, the fact is left out with no click, and the other
facts and the rows still apply. A Control whose every fact is `stated` still
applies, because its rows and documents go to the critic. The owner edits the
description or the Control.

**The rung**: own answers lie over a Control, and a Control lies over carried
answers. A pause answer or a follow-up correction can change a value a
Control wrote. An `unknown` answer at the pause can take a Control's fact back
for this job, and the follow-up cannot. A carried answer to a fact a Control
writes is dropped and listed with the reason `control-states`.

> **Amended by [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
> section 5, by the maintainer's ruling of 2026-12-29.** The rung holds for one
> question: an own answer to the question of the Control replaces the fact of
> the Control. For a question in parts, it replaces only the parts that it
> answers. Where an own answer to another question contradicts the fact of the
> Control, the service refuses the whole request. The submitter then changes the
> own answer, answers the question of the Control, or unticks the Control.
>
> **A waiting job stores as own only what the submitter answered**, part by part
> (`fact_answers.own_part`). So an untick takes away each part that the Control
> wrote. A sent part that is equal to the part of the Control is the part of the
> Control, because a page can send it back beside an answer to another part.
> This holds also where the same request unticks the Control. An equal part is an
> own answer in two cases: the job held an own or a carried answer to that part
> already, or a share covers the element. An answer in one value has one part,
> and the same rule holds for it.
>
> **A note makes no answer own**, for each form of question, by the maintainer's
> ruling of 2026-12-29. A note (`FactAnswer.detail`) belongs to the whole answer.
> The job keeps the note also where the answer has no own part, and `facets` is
> then empty (`FactAnswer.only_note`). So a person who writes a note to confirm
> the answer of a Control gets the question again after an untick. An
> amendment and a new analysis carry only the own answers ([ADR
> 0079](0079-a-new-analysis-can-carry-an-earlier-job-s-answers.md)). The state `changed` marks a fact of a Control only where an
> own answer gives one of its parts another value. A carried answer is split in
> the same way: only the parts that a Control writes are dropped, and an untick
> brings them back.

**A submission with Controls and no questions continues at once.** A job that
does not pause shows no model before its lanes run, so it has no point where a
Control's facts and their lines of the answers Source can be written. So a job
with Controls pauses after its assertion pass, also with the questions off,
and the record keeps that choice in `continues_at_pause`. The service then
continues the job at once with no own answers, as a continue with an empty
answer list does. Each copy takes its default resolution, and each applied
Control writes its open facts and their lines of the answers Source. A refusal
leaves the job paused and the page shows it: a two-value conflict, a value the
fact cannot hold, or an admission refusal. The job row keeps the refusal's
words in `continue_refusal`, so a restart keeps them, and the admission of a
child of the job clears them. The owner unticks a Control and continues, and
the extraction does not run again. The job keeps its own copy of each Control,
so an edit in Controls changes only a later analysis. A submission with no
Controls and no questions does not pause. The submission refuses
`answers_from` without `questions`.

**A restart does not continue a job.** The maintainer ruled this on
2026-11-05. A job that waits to continue, with no task in the process and no
stored refusal, stays paused. The page shows a fixed reason, that the app did
not continue the job, and the start button. The page does not start the
analysis by itself, so no run starts without a click. The same reason shows
where a continue of the job ended without a report.

**Two Controls that write one fact with two values refuse the save.** The
refusal names the two Controls, the fact and the two values. The check runs at
submission on the resolved elements, after the zone fan-out and the ticks. Two
Controls with one value pass, and the job records both as writers. Facets merge
as `merged_facts` merges them, and only a facet stated twice with two values is
refused.

**The work grows with the distinct facts, and not with the Controls.** The
Controls of an account, their facts and the elements of a zone multiply. So
Controls that state one fact share one `ControlFact` on each element, and the
answer check reads it once. The pause lists each fact once in `control_facts`
and the candidates of each zone once in `control_zones`, and the offer of each
Control names them by index and by ID. Each refusal of the request itself
comes before the check of the Controls. The answers of one account build one at
a time, off the event loop, as its reads do (`built_off_loop`).

**The job keeps `control_facts`, and `fact_origin(key)` is the one reader of
a fact's rung.** `control_facts` holds one entry per applied Control: the
Control's ID and the fact answers it wrote after scope resolution. The row of
a waiting job holds a shared fact once, as the paragraph on the Controls
section says.
`JobRecord.written_answers` lays the list on its rung. `fact_origin` returns `correction`,
`draft`, `answer`, `control` with the Control's ID, or `carried`. The answers
Source carries one line per Control fact, and the line names the Control. A
fact a Control wrote and an owner later changed has two lines, and the model
holds the owner's value.

**A fact a Control writes is not asked.** It is listed under "Your answers"
with the mark "from Control <name>" through `fact_origin`. The owner may change
the value there at the pause, and the mark then reads as an own answer with
the Control's value as "was". A fact no question of the job asks is still
written and listed.

**The report has a Controls section, and the job's copy is its one reader.**
One entry per applied Control holds its name, its resolved scope, its documents
with their class, and each fact with a state from the closed set `written`,
`changed`, `stated`, stored in the job row's `control_facts` at each pause
save and on the Resumed Job, because the copy is written once (ADR 0127). The
row of a waiting job keeps a fact that several Controls state once, under the
first of them, and a fact that they write holds its merged answer. The Resumed
Job records each writer.
Nothing recomputes a state from the model. The rows and their outcomes join
the entry (ADR 0126). A Control the owner left out is listed with its reason
(ADR 0124). The Markdown and the JSON export carry the section.

## Considered options

- **A Control over a stated value.** Rejected: a configuration file beats a
  transcript, but a stale Control then hides a change the description reports.
- **A Control over own answers.** Rejected: a typo in a Control then blocks a
  job until a resubmission.
- **The narrower scope wins between two Controls.** Rejected: "internet-facing"
  and "behind WAF" are both true, and one attribute cannot hold both.
- **An `origin` field on `FactAnswer`.** Rejected: 37 readers see a field most
  ignore, and the lists would be a second reader.
- **Each Control-written question asked pre-filled.** Rejected: a zone Control
  over twelve elements costs twelve confirmations.
- **A refusal on a `stated` fact.** Rejected: blocks a job on a fact that
  already has a value.
- **A restart continues each waiting job.** Rejected by the maintainer's
  ruling: the job then runs with no page open and no click.
- **The refusal in process memory.** Rejected: a restart loses it, and the
  page then starts the analysis by itself.

## Consequences

The change review gains the count "answered by a Control". A Control of the
whole application writes no fact (ADR 0123), so a Control never writes a
Capability.
