# 114. A shared answer is stored with the elements it covers

- **Status**: accepted
- **Date**: 2026-10-31
- **Effort**: [#2029](https://github.com/mstarks01/katra/issues/2029) (package 2, second step)
- **Relates to**: [ADR 0081](0081-a-question-kind-is-asked-once-for-the-system.md),
  [ADR 0113](0113-a-shared-answer-covers-the-elements-a-person-ticks.md), whose
  ticked elements this stores, and
  [ADR 0070](0070-a-follow-up-saves-a-draft-in-batches.md), whose draft holds
  shares too

## Context

A page asks a box of same-shape questions once, and a person ticks the elements
the answer covers (ADR 0113). The page sent one ordinary answer for each
ticked element. After a save, the service could not tell a shared answer from
separate answers, so a reload, a resume, the API and an export lost which
elements the answer covered and which elements were exceptions.

A job's fact answers have 37 readers in 8 files: admission, a report's
conditions, the answers Source, carried answers, the API and others.

## Decision

**A shared answer is a stored record** (maintainer's decision of
2026-10-31). `AnswerSet.shares` holds each `SharedAnswer`: the answer, whose
key is the question's shape with the element left empty, and `covers`, the
exact elements it covers. A request body carries `shares`, and the questions
route returns `answered_shares` and `draft_shares`.

**The service writes each covered element's answer when it admits the share.**
Admission expands each share into one fact answer for each covered element,
and checks each one as any other answer. So the 37 readers stay as they are,
and each reads a covered element's answer as that element's own. The other
design stores only the share and derives each element's answer when it is
read. Precedence and retraction would hold by construction, but every reader
would have to read the derived answers, and one missed reader would disagree
with the rest.

**The precedence is stated, part by part.** A covered element holds each part
of the share's answer, and its own answer to each other part:

- A submission that gives a covered element its own answer to a part of the
  share, or a note beside the note of the share, is refused. So is a submission
  with two shares of one question.
- A later answer of an element's own wins for the parts that it names. The
  element leaves the share, and a second share of the same question holds what
  the first one still writes there, for that element alone. An own answer to
  other parts changes no share, and an own answer to each part of the share
  leaves nothing of it.
- In a draft of a report, a share takes the place of the parts that it names
  in the element's own draft answer.
- A share replaces the earlier share of its question, and at a pause a part that
  only the earlier share answered goes. An element that leaves
  `covers` loses only the parts and the note the share wrote, and an empty `covers` takes
  the share back from every element.

**Each covered element counts as a fact answer** toward the bound of one
request and toward the limit a job holds. A report's draft holds its shares as
sent; `SentAnswers.written` writes them out where a reader needs each element's
answer, such as `held_answers`.

**The stored shares tell which parts of a fact answer a share wrote.** An own
answer to one part gives a job two shares of one question, and never two that
cover one element. So a withdrawal needs no field that records the origin of a
part ([#3142](https://github.com/mstarks01/katra/issues/3142)).

**A page sends the shared parts of a row where a hand edit takes the element
out of its share.** They are then the element's own. An untick clears these parts
of the row, and the page sends the share without the element. So the service keeps
a shared part after an edit and removes it after an untick. A shared part that a
person sets to "(leave unanswered)" in the row goes from that element too.

**A box shows one share of its question, the first one with the most parts.** A
changed share replaces each share of the question. So the page sends the
answer of each element that another share covers as the element's own, as its row
shows it. A client of the API sends such an answer itself.

## Consequences

Both pages send a box's answer as one share of the elements ticked, and an
element the saved share covers keeps holding it while the box does not list it. The
first-run page shows a covered element under "Your answers", marked as a shared
answer. The report page restores each box from the draft's shares over the
shares its run read. Beside each shared answer a line names the elements it
covers, and "Undo" puts back the answer before its last change. It also puts back
the own answer and the own note of each element of the box that the shared answer
wrote since. This includes an element that a person ticked after that change. It
does not include an element that the box does not list. A blank shared answer
takes the held share back, as an empty `covers` does. So "Undo" of the first
shared answer does too. A note in a shared answer that is blank is not saved, and
the page says so. The report export prints an answer that a share wrote in whole
as one shared answer with its count of elements; a correction to a final report
is its element's own answer.

A job that carries another job's answers (ADR 0079) or an amendment's new job
(ADR 0072) carries each covered element's answer, not the share. A correction
to a final report is an element's own answer, kept beside the report; it
leaves the stored shares as they were.

An enforcing element and a closed set of control categories are not part of
the record. Package 2 of #2029 takes them up next, with their own decision.

## Evidence

`tests/test_answer_shares.py`.
