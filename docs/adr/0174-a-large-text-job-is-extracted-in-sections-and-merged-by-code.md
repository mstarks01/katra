# 174. A large text job is extracted in sections and merged by code

- **Status**: accepted
- **Date**: 2026-12-20
- **Effort**: [#2804](https://github.com/mstarks01/katra/issues/2804) steps
  (b2) and (c), under the rulings of 2026-12-19 and 2026-12-20
- **Amends**: [ADR 0001](0001-sources-replace-description.md) and
  [ADR 0173](0173-code-builds-the-model-of-a-job-whose-sources-are-diagrams.md)
- **Amended by**: [ADR 0175](0175-the-full-system-model-is-the-one-extraction-format.md),
  which removes the `compact-v4` transport, so each deployment cuts a large
  text into sections; and
  [#3092](https://github.com/mstarks01/katra/issues/3092), which
  records each citation that goes with its element

## Context

The output of one `extract` call grows with the parts that its input states.
On `gemini-3.8-flash`, at the worst measured rate, one call reaches 75% of its
cap at about 32 parts (#2804). ADR 0173 took the diagrams of a job out of the
call. A long text still goes to one call.

## Decision

**Code cuts a large text into sections** (`katra.sections`). The text
Sources of a job are each Source except the answers Source and the diagrams
that go to the code path of ADR 0173, so a refused diagram and a confirmed
image reading are text Sources. Where the text Sources hold more than
`SECTION_BYTES` (2,048) together, or where a diagram goes to the code path of
ADR 0173 beside a text Source, `extract` makes several calls
(`katra.sections.extract_plan`). Code cuts each text Source by itself, and then by size, so a section
never spans two Sources and each section carries the label of its Source. A
section holds at most 2,048 bytes. Code cuts at the first of these that
gives pieces: a Markdown heading outside a code fence, a blank line, a line
break, a sentence end that follows no common abbreviation, white space, and
last a byte at the end of a UTF-8 character. No cut falls inside a code fence,
unless the fence alone is above the bound. In a transcript, a line break is a
cut point only before a line that starts a speaker turn, after an optional
time stamp, or before a WebVTT cue line. A diagram that the
code path does not model, such as a refused diagram or a confirmed image
reading, is never cut, so it is one section that can hold more than 2,048
bytes. The answers Source goes to no call. A job with more
than `MAX_EXTRACT_SECTIONS` (60) sections is refused at the admission
(`SectionLimit`). Before the split, a job whose description and transcript
Sources hold more than 60 × 2,048 bytes together is refused
(`katra.sections.text_bytes`), because the split cuts only those Sources.

**Each call reads only its own part.** A section call reads its section, and
a diagram batch of a mixed job reads the diagrams. So a diagram never reaches
a text call. A section call can write a **stub**: the name and the type of an
element that another part describes, with each other attribute `unknown` and
no quote. Code writes the label of each quote of a section. Where a section
writes other values on a stub, code keeps the name and the type, removes the
values, and records them in `stripped_stubs`. A section answer that gives no
model gets one re-ask of that call, with the place and the message of each
fault as data. A job gets at most `MAX_SECTION_REASKS` (6) re-asks, so more
faulty section answers fail the job as `section_answers_invalid`. A second
fault of one section fails it as `section_answer_invalid`.

**Code merges the models by the slug rule** (`katra.merge`), attribute by
attribute. Two values that are equal after case folding and white space are
equal. Two different values of an attribute that can hold `unknown` give
`unknown`, the element keeps the quote of each part, and each claim goes to
`notes` with its label. Code does not decide that one value refines another,
such as `Postgres` and `Postgres 13`. One speaker who corrects their own
statement in a later section of one Source gives the later value. Tags and
quotes take the union, and prose is joined with its labels. An element holds
a list of citations. Where the merged model holds no zone, code writes one
that covers the system, as rule 2 of `extract.md` asks. That zone cites no
quote, its kind is `other`, and an Assumption says that code wrote it
(ADR 0032). It places no element: each element whose placement no Source
states stays `unknown` (ADR 0039). `covering_zone` names it, and the citation
rule of the gate skips it.

**One join call makes the three decisions that code cannot make**, each from a
closed set that code writes into its schema: the element that a stub with no
match names, the elements of one type that are one thing under two names, and
the value of an attribute that cannot hold `unknown`. A type conflict exists
only where the units state two types of one slug and no unit holds that slug
in both types. Code resolves the groups first, and applies a conflict's choice
to the final ID of the whole group. Code writes the Assumption of a chosen
value. Code drops a stub that the join matches to no element, and each flow
that runs to it, and records each one in `dropped_stubs`. Each limit of the
join has its own typed failure, before the join: roster rows and stubs above
`MAX_ROSTER_ROWS` (300) are `join_roster_limit`, distinct data flows and stubs
above `MAX_FLOW_ROWS` (300) are `join_flow_limit`, and a join input above the
input limit of the model of `extract` is `join_input_limit`. A join answer
that gives no model fails the job as `join_answer_invalid`. Section answers
that merge into no model with no join fail it as `section_answers_invalid`.

**The emission holds the first citation of each element.** The schema that a
model fills holds one quote for each element and does not change, so code
writes the merged model to `merged_model`, and the first gate reads that key.
The repair node reads one citation of each element: the citation that an issue
names, or the first. The overlay puts the other citations back.

**A repair keeps what code wrote, in one overlay.** The repair view shows the
zone that code wrote. After a repair, on either scope, one overlay
(`overlay_repair`) runs each step once. It builds each element once: an
element that the repair did not read stays as it was, and an element that it
read takes the repair's one citation at the index that the view showed, keeps
each other citation, and loses each refused citation that the repair did not
read, which code records in `dropped_citations`. It puts back the zone that
code wrote, unchanged, in place of whatever the repair returned under its ID,
with `covering_zone`, and `stripped_stubs`. It recomputes `dropped_stubs`
from the final model, by the stub's ID or slug. It computes `excerpt_repairs`
once from the final citations, matched by value: the repair's own records
first, and a first-gate record only where its citation is still held, at its
final index (`kept_excerpt_repairs`, the one reader). Another boundary that
the repair adds meets the gate as any boundary does. A model's answer that
holds one of those keys is refused.

> **Amended by [#3092](https://github.com/mstarks01/katra/issues/3092).**
> `dropped_citations` also records, with the code `element-removed`, each
> citation that the repair did not read of an element that the repair removed,
> or gave a new ID that code does not follow.

**The assertion pass reads the same sections** (`katra.graph.assert_callback`).
On the `full` transport, a job with a plan of text calls makes one `assert`
section call for each text call, and one more call that reads the diagrams of
the plan alone. The calls follow the order of the units of the merge: the
diagrams first, then the sections (`katra.sections.assert_section_calls`). A
job of one call, a job of diagrams alone, and a job of one text call and no
diagrams, keep one call. Each call reads
its own section, and a System Model of the elements that its unit of the
merge names, all zones, and the flows between those elements
(`section_views`). The view comes from the model after the repair: an ID that
the repair renamed maps to the element of the same type and name, and an
element that the repair added goes into every view. A call does not see an
element that only another section names, but a row may name it, and the
resolver matches the name against the whole model. The prompt of each call
is `assert.md` with the delta `assert-section.md`.

**The resolver reads the section calls** (`katra.assertions.AssertCall`). The
node answers the rows of every call as one proposal, and writes each call:
its count of rows, the label and the kind of its Source, and the offsets of
its section. A job of one call keeps its rule: above `MAX_ASSERTIONS` (500)
rows, the whole proposal is refused. In a job in sections:

- The rows of a call above 500 drop, with one `call-over-cap` issue that
  names the call and counts its rows, and the other calls keep theirs.
- Code locates each quote of a row first in the section of its call
  (`SectionVoice.locate`, the locator that the merge reads too). Where the
  section holds the quote exactly once, that span stands, and it names its
  section (`SupportSpan.section`), so the gate asks whether the quote is
  unique in that section. The gate folds each section once in one pass, and
  refuses a span whose section is no section of the job's plan. A span with
  no section, and an issue with no count, serialize as before, so the catalog
  of a job of one call keeps its digest. Report schema 4.7 holds the new
  fields and codes. Code searches the whole Source only where the
  section does not hold the quote.
- Code resolves each row first. Then, where one speaker of one transcript
  states a row in a later call on the same place (`place_identity`: subject,
  predicate and scope), with another assertion ID, the later row stands, and the
  earlier row goes with a `superseded-by-speaker` issue. A later `unknown`
  never replaces a stated value. Code keeps the last row of each speaker. The
  rule is `katra.merge.same_voice`.
- The speaker of a quote is the speaker of the turn that holds it
  (`katra.sections.Turns`). The merge and the resolver read it, and no rule
  reads the speaker that a model writes. Code reads speakers only in a
  transcript, because code cannot tell a speaker from the structure of a
  Source of another kind. So a correction in a description gives
  disagreeing values, where a model's speaker gave the later value before. The resolver reads
  the turn of the first span of a row, where that span lies in the row's own
  section. Code reads the turns of each Source once.
- Code does not decide that one value refines another: both rows stand, and
  the record holds the disagreement.
- Code merges the rows of one identity in one pass, and cuts the spans to
  `MAX_SPANS` while it collects them. The rule does not depend on the order
  of the rows (#961): the fields come from the row that ranks first, and its
  spans come first. On the one-call path too, an identity of three rows or
  more can now hold its spans in another order than before, and `MAX_SPANS`
  can keep other spans. An identity of two rows keeps its order.
- After that merge, the catalog keeps at most `MAX_JOB_ASSERTIONS` (2,000)
  extracted rows and `MAX_SUBJECTS` subjects. The rows that code wrote come
  first, then the rows of the calls in the order of the units. Code cuts each
  row that does not fit and reads the next row. One `catalog-cut` issue counts
  the cut rows and names the first 20 of them. No cut empties the catalog.

`AssertionRecord.refusals` counts each row that these three issues remove as
lost, from the counts of the issues.

**The deadline of a job counts its waves** (`katra.job_deadline`). A job holds
`widest_fan_out()` places, so a stage of `n` batch calls runs in
`ceil(n / places)` waves: each phase of `extract`
(`katra.sections.extract_phases`), the section calls of `assert`, the target
batches of the lanes, and the batches of the critic and of its re-ask. The
base deadline (`job_deadline_ms`) covers one wave of each stage. The deadline
of a job adds `wave_allowance_ms` (120 s, not measured) for each wave beyond
that. A job pinned to an upstream with a row in `[bounds_by_upstream]` scales
the allowance by that row's `job_deadline_ms` over the base. The admission sets it from the plan and the widest lane batches of the
selection, and writes it in the job record. After the gate, `prepare` sets it
again, once, from the lane batches of the job's own model. That change never
moves the deadline later than it is, so it cannot undo a stop, and it does
nothing once the run or its loop has ended.

**The admission counts the calls of the job.** A job reserves its diagram
batches, its sections, one join call for a job with text, and
min(6, sections) re-asks (`katra.sections.reserved_calls`, the one reader).
Each reserved call counts the section instruction again. A job also reserves
its `assert` calls (`katra.sections.reserved_assert_calls`). The join and the
re-asks are skipped where they are not needed, so the count is an upper
bound. The widest bound of the two nodes, 89 calls of `extract` and 61 calls
of `assert`, is 150 calls, and it sets the retry capacity of the process.

## Consequences

- The output of one call no longer grows with the text. At 2,048 bytes, six
  corpus cases take the path of sections (07, 13, 14, 15, 16 and 21).
- Each call sends the prompt again. A section call is shorter than the call of
  the whole text.
- A `compact-v4` deployment keeps one call for each job, so its output still
  grows with the text.
- The output of one `assert` call no longer grows with the text.
- A widest job runs longer than the base deadline, and its deadline says by
  how much. The allowance for each wave is not measured.
- A diagram that alone fills the output of one call is not split.
- The effect on report quality is not measured. It needs paid runs.

## Considered options

- **A roster call first, then sections that read the roster.** Rejected: its
  output still grows with the parts, and it adds a call in series.
- **The join decides each value.** Rejected: code decides each value that a
  fixed rule over the parts settles, and the join makes only the choices from
  closed sets that remain.
