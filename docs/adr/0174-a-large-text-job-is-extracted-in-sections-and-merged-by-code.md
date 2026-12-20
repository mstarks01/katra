# 174. A large text job is extracted in sections and merged by code

- **Status**: accepted
- **Date**: 2026-12-20
- **Effort**: [#2804](https://github.com/mstarks01/katra/issues/2804) step
  (b2), under the rulings of 2026-12-19 and 2026-12-20
- **Amends**: [ADR 0001](0001-sources-replace-description.md) and
  [ADR 0173](0173-code-builds-the-model-of-a-job-whose-sources-are-diagrams.md)

## Context

The output of one `extract` call grows with the parts that its input states.
On `gemini-3.8-flash`, at the worst measured rate, one call reaches 75% of its
cap at about 32 parts (#2804). ADR 0173 took the diagrams of a job out of the
call. A long text still goes to one call.

## Decision

**Code cuts a large text into sections** (`katra.sections`). Where the text
Sources of a job hold more than `SECTION_BYTES` (2,048) together, or where a
diagram goes to the code path of ADR 0173 beside text, `extract` makes several
calls. Code cuts each text Source by itself, and then by size, so a section
never spans two Sources and each section carries the label of its Source. A
section holds at most 2,048 bytes. Code cuts at the first of these that
gives pieces: a Markdown heading outside a code fence, a blank line, a line
break, a sentence end that follows no common abbreviation, white space, and
last a byte at the end of a UTF-8 character. No cut falls inside a code fence,
unless the fence alone is above the bound. A diagram that the code path does
not model is never cut. The answers Source goes to no call. A job with more
than `MAX_EXTRACT_SECTIONS` (60) sections is refused at the admission
(`SectionLimit`), and a job whose text holds more than 60 × 2,048 bytes is
refused before the split.

**Each call reads only its own part.** A section call reads its section, and
a diagram batch of a mixed job reads the diagrams. So a diagram never reaches
a text call. A section call can write a **stub**: the name and the type of an
element that another part describes, with each other attribute `unknown` and
no quote. Code writes the label of each quote of a section. Where a section
writes other values on a stub, code keeps the name and the type, removes the
values, and records them in `stripped_stubs`. A section answer that gives no
model gets one re-ask of that call, with the fault named, and a second fault
fails the job as `merge_answer_invalid`.

**Code merges the models by the slug rule** (`katra.merge`), attribute by
attribute. Two values that are equal after case folding and white space are
equal. Two different values of an attribute that can hold `unknown` give
`unknown`, the element keeps the quote of each part, and each claim goes to
`notes` with its label. Code does not decide that one value refines another,
such as `Postgres` and `Postgres 13`. One speaker who corrects their own
statement in a later section of one Source gives the later value. Tags and
quotes take the union, and prose is joined with its labels. An element holds
a list of citations. Where the merged model holds no zone, code writes one
that covers the system.

**One join call makes the three decisions that code cannot make**, each from a
closed set that code writes into its schema: the element that a stub with no
match names, the elements of one type that are one thing under two names, and
the value of an attribute that cannot hold `unknown`. A type conflict exists
only where the units state two types of one slug and no unit holds that slug
in both types. Code resolves the groups first, and applies a conflict's choice
to the final ID of the whole group. Code writes the Assumption of a chosen
value. Code drops a stub that the join matches to no element, and each flow
that runs to it, and records each one in `dropped_stubs`. A merge whose
roster and stubs pass `MAX_ROSTER_ROWS` (300), whose flows and stubs pass
`MAX_FLOW_ROWS` (300), or whose join input passes the input limit of the
model, fails before the join as `join_roster_limit`. A join answer that gives
no model fails the job as `merge_answer_invalid`.

**The emission holds the first citation of each element.** The schema that a
model fills holds one quote for each element and does not change, so code
writes the merged model to `merged_model`, and the first gate reads that key.
The repair node reads one citation of each element: the citation that an issue
names, or the first. The overlay puts the other citations back.

**The admission counts the calls of the job.** A job reserves its diagram
batches, its sections and one join call for a job with text. The join is
skipped where it has no decision to make, so the count is an upper bound. The
widest bound, 22 + 60 + 1 = 83 calls, sets only the retry capacity of the
process, which also covers each re-ask.

## Consequences

- The output of one call no longer grows with the text. At 2,048 bytes, six
  corpus cases take the path of sections (07, 13, 14, 15, 16 and 21).
- Each call sends the prompt again. A section call is shorter than the call of
  the whole text.
- A `compact-v4` deployment keeps one call for each job, so its output still
  grows with the text.
- The effect on report quality is not measured. It needs paid runs.

## Considered options

- **A roster call first, then sections that read the roster.** Rejected: its
  output still grows with the parts, and it adds a call in series.
- **The join decides each value.** Rejected: code decides each value that a
  fixed rule over the parts settles, and the join makes only the choices from
  closed sets that remain.
