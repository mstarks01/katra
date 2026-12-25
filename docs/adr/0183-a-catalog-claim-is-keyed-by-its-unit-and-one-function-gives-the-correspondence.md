# 183. A catalog Claim is keyed by its unit, and one function gives the correspondence of two assessments

- **Status**: proposed
- **Date**: 2026-12-25
- **Effort**: [#2917](https://github.com/mstarks01/katra/issues/2917), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 10
  and 12 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107),
  the [amendment to rule 12](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050905304),
  and the maintainer's three rulings of 2026-12-25 on proposals 14, 15 and 16
  of that statement.
- **Amends**: [ADR 0031](0031-a-claim-identity-carries-no-direction.md), whose
  part "Framework parity" gives a catalog Claim its identity from the
  requirement and the place it was ruled in: the identity holds the unit and no
  place; [ADR 0060](0060-two-mechanisms-at-one-place-are-two-findings.md), under
  which a finding joins the first finding whose mechanism it overlaps, and the
  follow-up comparison and the ledger each apply the mechanism rule in their own
  order: the correspondence function is the one rule that pairs two findings,
  and no order chooses.
- **Relates to**: [ADR 0028](0028-a-draft-states-its-direction.md), whose
  `direction` and the critic's verdict are a status, which no step of the
  correspondence reads;
  [ADR 0061](0061-two-sibling-flows-are-two-places.md),
  [ADR 0062](0062-a-cited-row-is-part-of-a-claims-mechanism.md) and
  [ADR 0099](0099-a-flow-is-a-sibling-only-in-its-own-graph.md), whose
  mechanism this keeps;
  [ADR 0097](0097-a-stride-threat-naming-only-trust-zones-is-dropped.md),
  which states that a catalog Claim with no element is an ordinary case;
  [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md),
  whose coverage does not change;
  [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  under which a Baseline and the marks of a **Case Sitting** stay readable.
- **Evidence**: the comments on #2913:
  [test 23](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047111473)
  and [experiment 33](https://github.com/mstarks01/katra/issues/2913#issuecomment-8052156309),
  and the counts of tracked files in the part "What ruling 1 costs". No person
  signed a measurement, and no model ran. Each figure that rests on local runs
  under `evals/runs` says so. Those files are not in git, so a reader of the
  tree cannot compute those figures again.

## Context

A **Claim** of a catalog package names one unit of a published catalog, such
as one **ASVS Requirement**. Such a package declares a catalog identifier for
its Claims (`IDENTIFIER_OF` in `evals/harness/fingerprint.py`), and its Claims
carry no verb. A package with an open claim set composes its key from a lane, a
verb and a place.

Two readers compute the identity of a catalog Claim today. They read different
fields:

| Reader | What it reads for a Claim with no verb | Who calls it |
| --- | --- | --- |
| `finding_key` in `katra.claim_identity` | the framework and the unit (`unit_of`) | `katra.report_changes`, and through it `webapp/report_page.py` |
| `fingerprint` and `key_claim` in `evals/harness/fingerprint.py`, version 5 | the framework, the lane, the folded targets, the scope and the catalog identifier | the review queue (`queue.py`), the sitting (`sitting.py`) and the writing instrument (`writing.py`). The STRIDE scorer (`scorer.py`) calls it for an unmatched STRIDE draft only. |

`VERSION_FOR` gives version 5 to the catalog package and version 6 to the
package with an open claim set. Each version hashes the folded targets, so the
eval reader compares the place of a catalog Claim by equality.

### What `report_changes` does today

`report_changes` matches each Claim of the later **Report** to the first Claim
of the earlier Report that has the same `finding_key` and a mechanism that is
not distinct (`distinct_mechanisms`, ADR 0060). Each earlier Claim answers for
one later Claim. So the result depends on the order of the Claims in each array
of a Report.

Experiment 33 measured this:

| Data | Ordered pairs of Reports | Keys whose result depends on order |
| --- | ---: | ---: |
| The four tracked Baselines, all STRIDE | 156 | 0 |
| Local STRIDE runs, not in git | 4,324 | 1,546 |
| Local ASVS runs, not in git | 130 | 0 |

A catalog package cannot tie today. The claim ID of an ASVS Claim is its unit,
and `fan_in.drop_duplicate_ids` keeps one Claim for each ID. The order
dependence comes from the mechanism beside the key of the open claim set. On
one stored pair of local runs of case 01, one order of two Claims gives
"unchanged, unchanged" and the other order gives "changed, changed".

### What the scorers and the ledger do today

| Code | How it pairs two findings |
| --- | --- |
| `score_case` in `evals/harness/scorer.py` (STRIDE) | The matcher (`SubsetVerbIdentity`: one lane, `endpoint_subset`, one action) rules on each pair of a reference and a draft. `_assign` calls `matching.maximum_match` with the must-find references first and then by reference index. The count is the maximum in each order. Where more than one maximum match exists, that order and the order of the drafts choose the pairs. |
| `score_case` in `evals/harness/applicability.py` (ASVS, through `PACKAGE_SCORERS`) | It compares sets of requirement IDs (`applied_requirements`). It reads no place and pairs no two Claims. |
| `Ledger.verdicts_for` in `evals/harness/ledger.py` | A vote answers a finding where the fingerprints are equal and the mechanisms are not distinct. Where two live votes of one voter apply, the later vote answers. The scorer, the writing instrument, the queue and the agreement standings call it. |
| `Ledger.current` | A later vote of one voter replaces an earlier vote on the same fingerprint, unless the two mechanisms are distinct. The append-only file gives the order. |
| `identity_of` in `evals/harness/ledger.py` | A finding joins the first finding under its fingerprint whose mechanism it overlaps, in the order of the call. `Ledger.pool_members` and the queue call it. |
| `current_marks` in `evals/harness/sitting.py` | A mark answers the finding whose key is equal to the mark key, or whose older key (`MarkTarget.aliases`) is equal to it. |

### What the evidence shows

- **The place of a catalog Claim moves between runs.** Over local ASVS runs
  (test 23), the kept findings of two runs of one case agree by 0.44 (mean
  Jaccard) by unit alone, and by 0.22 by unit and place.
- **Equality of place splits one finding, and non-overlap rarely does.** Over
  1,763 run-to-run pairs of one requirement (test 23, local), 1,008 have equal
  places, 497 overlap and are not equal, 251 have one empty side, and 7 do not
  overlap. So equality splits 755 pairs (43%), and non-overlap splits 7
  (0.4%).
- **Inside one job, the two readers agree.** A key of the unit alone and a key
  of the unit and the place give the same partition: 0 splits and 0 merges
  over 31 local ASVS Reports and over the 151 ASVS reference claims of the
  corpus.
- **A fingerprint cannot hold a correspondence.** A fingerprint is a hash of
  one occurrence. Equality of two hashes is an equivalence, and overlap is not:
  a finding at A and a finding at B each overlap a finding at A and B, and do
  not overlap each other.

## Decision

### 1. An occurrence and a correspondence are two things

**For a Claim of a catalog package, the unit is the key.** An **Occurrence** is
one Claim in one assessment: its key, its place and its mechanism. A
**Correspondence** is a relation between the occurrences of two assessments. An
occurrence in one assessment is separate from a correspondence between two
assessments.

**Overlap of place is evidence for a correspondence, and not the identity.**

### 2. The fingerprint of a catalog Claim holds no place

**The fingerprint of a catalog Claim holds no place**, by the maintainer's
ruling of 2026-12-25. The place of such a Claim reaches a reader only through
the correspondence.

The fingerprint of a package with an open claim set does not change. Its key
holds its place, and this ADR does not change that key.

### 3. One pure function computes the correspondence

**One pure function computes the correspondence**, by the maintainer's ruling
of 2026-12-25. `report_changes`, the scorers and the ledger call it.

- **List position, a claim ID and a status never choose a match.** The inputs
  are two sets of occurrences. A claim ID is a label in the output only, because
  it is a counter that is not stable between runs. A status, such as a verdict
  or a `direction` (ADR 0028), is an output value only.
- **An ambiguous correspondence stays visible, and never depends on order.**
  The function reports each ambiguous group with each of its candidates. It
  pairs none of them.
- **The function gives the same result under each permutation of each input.**

### 4. A finding with an empty place

**A finding with an empty place corresponds to its one candidate**, by the
maintainer's ruling of 2026-12-25. The finding has one candidate where the
other assessment holds exactly one finding of that unit.

**With two or more candidates, the group is ambiguous.** The function reports
the group as ambiguous, and it pairs none of its findings.

The reason: a catalog Claim with no element is an ordinary case (ADR 0097). A
rule that pairs an empty place with each place of its unit can make a split
from a place that nobody stated. A rule that pairs an empty place only with
another empty place loses each pair where one run names the element and the
other run does not.

### 5. A correspondence never decides coverage

**A correspondence of two findings between assessments never implies that a
Control covers each affected place.** Coverage keeps its exact check of the
unit and its present scope policy (ADR 0172). `katra.job_controls.covering_rows`
stays the one reader of coverage.

A link to a catalog never moves a finding out of the active set. The
correspondence gives no value to a verdict, to a status or to the active set of
findings. Experiment 33 found that `covering_rows` and `mitigated` give the
same result before and after each design that it compared.

### 6. What this ADR does not decide

This ADR does not decide these points. #2917 holds them until the maintainer
rules on each:

- how much overlap of place makes two occurrences compatible, and how the
  function chooses among compatible pairs;
- the rule for a split and the rule for a merge, which the amendment to rule
  12 requires before a fingerprint changes;
- how the function applies to a package whose key holds its place, and to a
  scorer that compares a draft with a reference claim;
- whether the scope stays in the fingerprint of a catalog Claim;
- whether a re-score of the sealed Baselines follows the change;
- the order of the code changes.

## What ruling 1 costs

**The catalog package gets a new fingerprint version.** `fingerprint` hashes
the folded targets for each version today, so the new version is the first
version that hashes no targets. `Components` keeps its `targets` field. The
correspondence reads the place from it.

**Version 5 stays computable.** `_older_keys_of` in `evals/harness/sitting.py`
computes each key that a reference claim had under each version of
`SUPPORTED_VERSIONS`. `current_marks` reads an older mark key through those
aliases. A merged sitting is a record that a person signed, so no file moves.

The stored records, counted on the tracked files:

| Record | Version 5 values of a catalog Claim |
| --- | --- |
| Case Sitting marks in `evals/review/submissions` | 429 mark keys in 21 files, 146 distinct values. A mark stores its key only. |
| Votes in `evals/review/votes` | 0. Each of the 286 votes is a STRIDE vote at version 6. |
| Sealed Baselines in `evals/baselines` | 0. Each of the four Baselines selects STRIDE only. |
| ASVS reference claims of the corpus | 151 claims. No two share a case and a requirement, so no two get one key under a version with no place, and each alias keeps one owner. |

So `ledger.rekey` moves no vote for ruling 1, and ruling 1 alone moves no
figure of a sealed Baseline.

**A re-score is a record of its own.** `run.py score` reads the code and the
**Ledger** of today over the saved reports of a sweep. A figure of a sealed
Baseline holds the votes and the code at the seal
([`evals/baselines/README.md`](../../evals/baselines/README.md)). A re-score that
reads another rule measures the rule change, not a change of quality. Ruling 2
can change which pairs the STRIDE scorer takes where more than one maximum
match exists. This ADR does not decide whether a re-score follows.

## Considered options

- **Keep equality of place at version 5.** Rejected: it contradicts rule 12,
  and it splits 755 of 1,763 run-to-run pairs of one requirement (test 23,
  local).
- **Put the overlap of place into the key.** Rejected: overlap is not
  transitive, so no key and no fingerprint can hold it.
- **Keep the first match in report order.** Rejected: the result depends on
  order, and an ambiguous case stays hidden. 985 of 1,000 shuffles of the
  synthetic cases of experiment 33 gave another result.
- **A maximum match with a tie-break.** Rejected: it gives one result in each
  order only through the tie-break, and it fell back to a claim ID 322 times
  over the local STRIDE runs of experiment 33, which are not in git.
- **An empty place corresponds to each place of its unit.** Rejected: it can
  make a split from a place that nobody stated.
- **An empty place corresponds only to another empty place.** Rejected: it
  loses each pair where one run names the element and the other does not.

## Consequences

- No code changes with this ADR. The function, the new fingerprint version and
  each caller come with the code of #2917.
- `report_changes` can show a correspondence that names two or more earlier
  findings, and an ambiguous group with its candidates.
- The place of a catalog Claim stays on each stored vote in `Components`, and
  it leaves the hash.
- `docs/agents/claim-identity.md` and `evals/harness/fingerprint.py` state that
  a catalog Claim is keyed by the identifier and the place it was ruled in. The
  code of #2917 changes both.
- No coverage, no verdict and no active set moves from a correspondence.

## Framework parity

Each rule is a property of a package, and not of its name:

- **A package whose Claims carry a catalog identifier** keys a Claim by its
  unit. Its fingerprint holds no place, and the correspondence compares the
  place beside the key. ASVS is such a package today.
- **A package whose key composes a lane, a verb and a place** keeps its key and
  its fingerprint. Its place is in the key. `report_changes` calls the
  correspondence function for its findings too. The mechanism beside its key
  (ADR 0060) does not change. Part 6 leaves open how the function compares the
  findings of such a package. STRIDE is such a package today.

## Licensing

Nothing here reproduces a governed sentence. The vocabulary is this
repository's.
