# 172. A ticked Control row is true, and code decides coverage

- **Status**: accepted
- **Date**: 2026-12-14
- **Effort**: [#2755](https://github.com/mstarks01/katra/issues/2755)
- **Supersedes**: the control step, the `controls` key of the critic view, the
  row rulings and the row outcomes of
  [ADR 0126](0126-the-critic-judges-each-control-row-in-a-control-step.md);
  the evidence files, the evidence limit and the credential scan of evidence of
  [ADR 0127](0127-a-control-is-a-row-with-evidence-objects-and-a-job-copies-it.md)
- **Amends**: [ADR 0123](0123-a-control-writes-facts-and-names-the-units-the-critic-judges.md),
  where it names the critic as the judge of a row and a document as evidence
  beside Sources; [ADR 0156](0156-the-admission-measures-the-rendered-sources-against-each-model.md),
  whose admission counted the evidence bytes of a critic prompt; and
  [ADR 0157](0157-code-refuses-what-it-can-prove-wrong-and-marks-the-rest.md),
  whose mark of a ruling that applies a Control is gone
- **Relates to**: [ADR 0013](0013-asvs-rules-applicability-and-never-a-pass.md),
  which rules that no state carries a pass;
  [ADR 0125](0125-a-control-fills-only-an-open-fact.md), the facts a
  Control writes, which this decision does not change

## Context

A Control carried evidence files, and the critic read them in a third step.
The owner could upload any plain text: Terraform, a firewall export, an email.
No rule said which lines count, so the critic could quote a commented line, a
line for another environment, or a line that a later line overrides.
`quotes_control` checked only that the quoted words occur in the file.

The evidence also added no truth. The owner writes the Control and uploads the
evidence, so both are the owner's statement. The critic could apply a row on
the Control's name alone, so evidence could only make a row harder to apply.

## Decision

The owner of the repository ruled on 2026-12-14 (#2755).

**A ticked row is true.** A ticked row says that the Control potentially
mitigates a finding on its unit. It needs no proof, and the service checks
nothing.

**A Control holds no evidence.** No upload, no object under the Control, no
evidence limit and no credential scan of evidence. The critic view holds no
excerpt. The credential table stays in `katra.credentials`, because the answers
Source reads it.

**Code decides coverage, with no model call.** The critic has two steps:
evidence and lane. The `control` rejection, `control_row` and
`refused_controls` are gone. After the critic, `assemble` moves each kept
finding that a row covers from `claims` to `mitigated_claims`, and writes each
covering row to `mitigating_rows`. `katra.job_controls.covering_rows` is the
one reader. A row covers a finding where both are true:

- The row names the finding's unit at the finest grain the package offers
  (`control_unit_of`): one ASVS requirement, one STRIDE category. A row on an
  ASVS chapter or section covers no finding, and `units_holding` is gone. A
  STRIDE unit is a lane, so the scope gives the narrowness.
- The Control's scope reaches the finding: the scope names an element or a
  trust boundary of the finding, or the scope is the whole application. A
  whole-application Control covers a finding on every element, and a finding
  that names no element.

**A covered finding stays in the report, in its own section.** The section is
"Mitigation applied", and it lists each finding of `mitigated_claims` with the
Controls that cover it. The finding is in no other findings list, its unit
reads as raised, and its open facts ask no follow-up question. No state reads
as a pass (ADR 0013): the finding keeps its verdict, and the Controls section
says that the service verified nothing. The CSV export keeps a row for the
finding, and its `controls` cell names each covering row.

**A row keeps its unit from the deferred set.** `partition_proposals` keeps a
proposal on a unit that a row names, of any kind, so the finding reaches the
critic and then the coverage rule. A kept finding that no row covers goes back
to the deferred set as a `ReturnedClaim`, which holds no refusal now.

**The Controls section reads the block.** Each row shows its outcome and the
findings it covers: `mitigates`, `not-reached` (a finding sits on the unit
outside the scope), `wider-unit` (the row names a unit that holds others),
`no-finding` or `left-out` (another package version). `row_outcome` is the
one reader.

The report schema is 4.4. A stored 4.3 job record gets 409. A job copy of a
Control from before this change holds evidence and does not load; a database
made before the change must be made again.

## Considered options

- **Keep evidence and fix the line rule.** Rejected: a file the owner uploads
  is still the owner's statement, so no line rule adds truth.
- **Keep the critic as the judge of a row, with no evidence.** Rejected: the
  judgement reads only the Control's name, and a model call adds cost and
  variance to a fact the owner states.
- **Keep a covered finding in `claims` with a mark.** Rejected: each findings
  list, the follow-up and the counts must then skip the mark, so the rule gets
  many readers.
- **A row on a chapter covers each requirement inside it.** Rejected by the
  ruling: a wide row hides findings the owner did not name.

## Consequences

The paid-inference budget is $0, so the change is verified offline: unit tests
of each case of the coverage rule, of the block checks and of the report
section, and the prompt lints over the two-step critic. The fix is verified by
the listed offline evidence; its live quality effect remains unmeasured. The
critic prompt is shorter, so a critic call reads fewer tokens on a job with a
Control.
