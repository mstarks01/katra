# 185. A lane agent states which Candidates a Claim answers, and code checks it

- **Status**: accepted
- **Date**: 2026-12-29
- **Effort**: [#3129](https://github.com/mstarks01/katra/issues/3129), the third
  gap of the provenance requirement of
  [#3123](https://github.com/mstarks01/katra/issues/3123), by the maintainer's
  ruling of 2026-12-29 to work the issue
- **Amends**: [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  section 6: the record states the link from a **Claim** to a **Candidate** that
  a lane agent stated
- **Relates to**: [ADR 0009](0009-a-bad-reference-costs-its-entry.md), whose rule
  a wrong link follows; [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md),
  whose scopes a conditional Candidate leaves open;
  [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md)
- **Evidence**: 212 distinct recorded reports with 4,414 STRIDE Claims, counted
  in #3129, and the offline evidence in the pull request. No live run measured
  the effect on the output of a lane.

## Context

A Candidate can be `conditional`: its facts hold together only if their scopes
do, and the record does not settle that. A reader of a Claim must see that the
Claim answers such a lead. A lane agent reads the Candidates of its lane and
answers with Proposals, and only the agent knows which lead a Proposal answers.

Code cannot compute the link. Of the 4,414 Claims, 33% fit no Candidate and 17%
fit two or more. One fit does not prove that the Candidate led to the Claim.

## Decision

**1. The lane agent states the link.** `Proposal.candidate_refs` holds the ID of
each Candidate that the claim answers, and none is the ordinary answer.
`as_lanes_read` in `katra.candidates` gives each Candidate its ID: its place in the
whole set of its lane. So the ID is the same in each target batch, and the
preparation and the fan-in give the same one. A rule gives no ID, so an ID moves
no digest of the rules and no `candidate_rules_version`.

**2. Code checks the link, and no value of it costs a claim or a lane.** The
fan-in resolves each ID against the Candidates that the call of the agent read.

| The agent writes | Result |
|---|---|
| an ID of its call | one `answered_candidates` entry |
| a repeated ID, or an ID with white space around it | one entry |
| an ID that names no Candidate of the lane | dropped, with the cause `unknown` |
| an ID that only another target batch read | dropped, with the cause `other-target-batch` |
| more than 20 IDs | the first 20 count, those of its call first, and one mark with the cause `over-limit` |
| a value that is not text | dropped, with the cause `unknown` |
| one text in place of a list | read as a list of one |
| nothing, `null`, an empty list or a blank ID | no entry and no mark |

The bound of 20 is in the schema that the provider reads, as for `evidence_refs`.
It is not a bound of the field, because a field that refuses a value drops the
claim. The free-text rule does not read the list, because it fails the lane. A
mark holds the text of the agent only where that rule admits it.

**3. The block keeps the link by the rule and the elements.** The two name one
Candidate in a lane: no two of the 8,046 Candidates of the parity inputs of the
two packages share both, and no two leads of the scoped fixtures do. The short
ID has a meaning in one lane input only, so the link does not hold it. Only the
mark of a dropped ID holds the text that the agent wrote. The facts, the
scopes and the open comparisons come from the record again, under the versions of
the rules that a load already checks.

**4. The link is a statement and no evidence.** It is no **Ground**, and it holds
no Claim up. The critic does not read it, no identity and no count reads it, and
code never adds a link that the agent did not state. The report shows it as the
statement of the agent.

**5. The schema version stays 4.13.** `answered_candidates` and
`unresolved_candidates` have defaults, and the rule of the
[report schema](../Report-Schema.md) asks for no bump there. A block with
`answered_candidates` of `null` holds no record of links. An empty list says that
no claim of the block names a Candidate.

## Consequences

- The prompt and the output schema of each lane hold the new list, in each
  package. The instruction digests move, so the execution fingerprints of a new
  run differ from those of an archived one.
- The list can pull an agent toward the Candidates and away from the claims that
  no rule found. The prompt says that a claim with no Candidate has equal
  standing. Only a live run can measure the pull.
- A proposal that becomes no Claim, such as a deferred ASVS requirement, has no
  link in the report.
- A load does not check that the rules give the Candidate of a link. A page
  shows such a link by its rule and says that the rules do not give the question
  again.

## Rejected

- **A link that code computes** from the elements of a Claim. It guesses for 17%
  of the Claims, and one fit is no cause.
- **The facts of the Candidate on the block.** That is a second copy of what the
  record gives, and the two can disagree.
- **A Ground that names a Candidate.** A lead would then support a finding.
