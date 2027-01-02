# 183. A catalog Claim is keyed by its unit, and one function gives the correspondence of two assessments

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2917](https://github.com/mstarks01/katra/issues/2917), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 10
  and 12 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107),
  the [amendment to rule 12](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050905304),
  and the maintainer's rulings of 2026-12-25 on proposals 14, 15 and 16 of
  that statement and on each open point of the draft of this ADR.
- **Amends**: [ADR 0031](0031-a-claim-identity-carries-no-direction.md) and
  [ADR 0060](0060-two-mechanisms-at-one-place-are-two-findings.md). The part
  "Framework parity" of ADR 0031 gives a catalog Claim its identity from the
  requirement and the place it was ruled in. Under this ADR, the identity
  holds the unit and no place. Under ADR 0060, a finding joins the first
  finding whose mechanism it overlaps, and the follow-up comparison and the
  ledger each apply the mechanism rule in their own order. Under this ADR, the
  correspondence function is the one rule that pairs two findings, and no
  order chooses.
- **Amended by**: [#3013](https://github.com/mstarks01/katra/issues/3013),
  which rewrites each Case Sitting mark to its current key and removes
  fingerprint versions 4 and 5.
- **Relates to**: [ADR 0028](0028-a-draft-states-its-direction.md), whose
  `direction` is the word of the lane and whose verdict is the word of the
  critic: no step of the correspondence reads either;
  [ADR 0061](0061-two-sibling-flows-are-two-places.md),
  [ADR 0062](0062-a-cited-row-is-part-of-a-claims-mechanism.md) and
  [ADR 0099](0099-a-flow-is-a-sibling-only-in-its-own-graph.md), whose
  mechanism this keeps;
  [ADR 0097](0097-a-stride-threat-naming-only-trust-zones-is-dropped.md),
  which states that a catalog Claim with no element is an ordinary case;
  [ADR 0172](0172-a-ticked-control-row-is-true-and-code-decides-coverage.md),
  whose coverage does not change;
  [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  under which a Baseline, a signed reference claim and the votes of a
  **Review Sitting** stay readable.
- **Evidence**: the comments on #2913:
  [test 23](https://github.com/mstarks01/katra/issues/2913#issuecomment-8047111473)
  and [experiment 33](https://github.com/mstarks01/katra/issues/2913#issuecomment-8052156309),
  and the counts of tracked files in the part "What rule 2 costs". No person
  signed a measurement, and no model ran. Each figure that rests on local runs
  under `evals/runs` says so. Those files are not in git, so a reader of the
  tree cannot compute those figures again.

## Context

A **Claim** of a catalog package names one unit of a published catalog, such
as one **ASVS Requirement**. Such a package declares a catalog identifier for
its Claims (`IDENTIFIER_OF` in `evals/harness/fingerprint.py`), and its Claims
carry no verb. A package with an open claim set composes its key from a lane, a
verb and a place.

Two readers compute the identity of a catalog Claim today. Neither reads the
place:

| Reader | What it reads for a Claim with no verb | Who calls it |
| --- | --- | --- |
| `finding_key` in `katra.claim_identity` | the framework and the unit (`unit_of`) | `katra.report_changes`, and through it `webapp/report_page.py` |
| `fingerprint` and `key_claim` in `evals/harness/fingerprint.py`, version 7 | the framework, the lane, the scope and the catalog identifier | the review queue (`queue.py`), the sitting (`sitting.py`), the writing instrument (`writing.py`) and the ledger (`ledger.py`: the check of a stored vote, and `rekey`). The STRIDE scorer (`scorer.py`) calls it for an unmatched STRIDE draft only. |

`VERSION_FOR` gives version 7 to the catalog package and version 6 to the
package with an open claim set. `HASHES_PLACE` says that version 7 hashes no
folded targets. `Components` keeps the targets, and the correspondence
function (`katra.correspondence.correspond`) compares the place of a catalog
Claim beside the key.

### What `report_changes` does today

`report_changes` gives each Claim of the two **Report**s to the correspondence
function, under the equality of `finding_key`. The function adds the mechanism
test (`distinct_mechanisms`, ADR 0060) and the place test. It pairs two Claims
only where each one is the single best partner of the other, so no order of
the Claims in a Report decides which rows there are.

Experiment 33 measured a match that takes the first Claim of the earlier
Report in report order:

| Data | Ordered pairs of Reports | Keys whose result depends on order |
| --- | ---: | ---: |
| The four tracked Baselines, all STRIDE | 156 | 0 |
| Local STRIDE runs, not in git | 4,324 | 1,546 |
| Local ASVS runs, not in git | 130 | 0 |

A catalog package cannot tie today. The claim ID of an ASVS Claim names its
unit: `Catalog.requirement_of` reads `V1.2.5` from `v5.0.0-1.2.5`.
`fan_in.drop_duplicate_ids` keeps one Claim for each ID. In experiment 33, the
order dependence came from the mechanism beside the key of the open claim set. On
one stored pair of local runs of case 01, one order of two Claims gave
"unchanged, unchanged" under that match, and the other order gave "changed,
changed".

### What the scorers and the ledger do today

| Code | How it pairs two findings |
| --- | --- |
| `score_case` in `evals/harness/scorer.py` (STRIDE) | `_match_in_lane` puts each reference with each draft of its lane, and the matcher (`SubsetVerbIdentity`: `endpoint_subset` and one action) rules on each such pair. `endpoint_subset` also refuses two sides that cite sibling flows that do not overlap (`distinct_mechanisms` over the channels, ADR 0061). The rulings are the key relation of two calls of the correspondence function (rule 8). The lane-error pass makes the same two calls over the references left `gone` and the drafts left `new`. |
| `score_case` in `evals/harness/applicability.py` (ASVS, through `PACKAGE_SCORERS`) | `score_applicability` pairs each positive record with each applied Claim through the correspondence function, under the equality of the unit (rule 8). `score_dispositions` joins each reference record to the Claim of its requirement, and reads no place. |
| `Ledger.verdicts_for` in `evals/harness/ledger.py` | For each voter, the correspondence function pairs the live votes of the voter with the findings of one assessment, under the equality of the fingerprint (rule 9). The scorer, the writing instrument, the queue and the agreement standings call it. |
| `Ledger.current` | The correspondence function compares each new vote with the live votes of its voter, and a vote that corresponds to an earlier vote replaces it (rule 9). The append-only file gives the order. |
| `finding_groups` in `evals/harness/ledger.py` | A group over two or more sides is a connected component of the joins of rule 9. `Ledger.pool_members`, `Ledger.double_voted` and the queue call it. |
| `unknown_marks` and `check_marks` in `evals/harness/sitting.py` | A mark answers the finding whose current key is equal to the mark key. `check_marks` refuses each other key. |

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

The maintainer ruled each rule below on 2026-12-25, except where a rule names
the statement of record.

### 1. An occurrence and a correspondence are two things

**For a Claim of a catalog package, the unit is the key.** An **Occurrence** is
one Claim in one assessment: its key, its place and its mechanism. A
**Correspondence** is a relation between the occurrences of two assessments. An
occurrence in one assessment is separate from a correspondence between two
assessments (rule 12 of the statement of record).

**Overlap of place is evidence for a correspondence, and not the identity.**
The place of a Claim is its folded elements only.

### 2. The fingerprint of a catalog Claim holds no place

**The fingerprint of a catalog Claim holds no place.** It holds the framework,
the lane, the catalog identifier and the scope. The scope stays, because it
names the **System Model** that the Claim was reached in: without it, the
Claims of two corpus cases about one requirement get one key. The place of a
catalog Claim reaches a reader only through the correspondence.

The fingerprint of a package with an open claim set does not change. Its key
holds its place, and this ADR does not change that key.

### 3. One pure function computes the correspondence

**One pure function computes the correspondence.** `report_changes`, the
scorers and the ledger call it.

- **Each caller gives the function only its key relation.** The key relation
  says which two occurrences have the same key. `report_changes` gives the
  equality of `finding_key`, and the ledger gives the equality of the
  fingerprint. A scorer gives the matcher of its
  package. For a catalog package, that matcher is the equality of the unit.
- **The function adds the mechanism test and the place test of rule 4.** No
  caller applies the place test itself. The matcher of a package with an open
  claim set keeps its channel test (rule 8).
- **The function owns each step after compatibility:** the score, the single
  best partner, the types and the ambiguous case. No caller applies one of
  these steps itself.
- **List position, a claim ID and a status never choose a match inside the
  function.** The inputs
  are two sets of occurrences. A claim ID is a label in the output only. In a
  package with an open claim set it is a counter that is not stable between
  runs, and in a catalog package it names the unit that the key holds. A
  verdict status (`VerdictStatus`) and a `direction` (ADR 0028) are output
  values only.
- **A status never chooses a pair inside the function.** A caller can limit
  its input to the Claims that its figure counts, and it states that limit.
- **The function gives the same result under each permutation of each input.**

Today `distinct_mechanisms` compares the controls of two mechanisms, and their
sibling channels, as two separate sets. It is true only where, for the
controls or for the channels, both sides name something and do not overlap
(`_apart` in `katra.claim_identity`). A reference claim has no grounds, so its
mechanism holds no control, and its controls never set it apart. Its sibling
channels can still set it apart (ADR 0061): 11 of the 395 STRIDE reference
claims of the corpus cite a flow that has a sibling flow.

### 4. Compatibility and the choice of a pair

**Two occurrences can correspond where the key relation holds, the mechanisms
are not distinct (ADR 0060), and, for a catalog key, the places share one or
more elements.** This is design (v) of experiment 33, with any overlap as the
threshold. Rule 6 gives the rule for an empty place.

**The function accepts a pair only where each occurrence is the single best
partner of the other.** The best partner has the largest share of common
elements (the Jaccard of the two places). Between two partners with the same
share, the best partner has the closest mechanism (the Jaccard of the two
mechanisms). The Jaccard of two empty sets is 1. So on a tie of place, a
reference claim, which has no control, has a draft with no control and the same
channels as its closer mechanism. An occurrence with an empty place takes no
part in this step, and the share of common elements is not read for it: rule 6
decides it. So a stated place wins over an empty place. An accepted pair has
the type `one-to-one`, and it leaves the set. The function then repeats, until
no pair is left to accept.

**The function returns the weaker candidates beside each accepted pair.** A
reader can then see that the function made a choice.

### 5. Each group that remains has a type

**A group that remains is a connected component of the compatibility relation
over the occurrences that no accepted pair holds.** The function gives each
such group a type, from its count of earlier and later occurrences, where each
place in the group is stated:

| Earlier | Later | Type |
| ---: | ---: | --- |
| 1 | 0 | `gone` |
| 0 | 1 | `new` |
| 1 | 2 or more | `split` |
| 2 or more | 1 | `merge` |
| 2 or more | 2 or more | `ambiguous` |

**A group that holds an empty place is `ambiguous` where the empty place has
two or more candidates, or where the group holds two or more occurrences on
one side** (rule 6).

**A group that no rule above types is `ambiguous`.** This is the default for
each shape that the rules do not name, so each group has a type.

**An occurrence that is left alone is `gone` or `new`, whatever its place,
also where its candidates are in accepted pairs.** So the ambiguous
sentences of rules 5 and 6 apply only to a group of two or more occurrences.
A weaker candidate that is left alone is such an occurrence, and the accepted
pair still lists it as a weaker candidate.

**An ambiguous correspondence stays visible, and never depends on order** (rule
12 of the statement of record). The function reports each ambiguous group with
each of its candidates. It pairs none of them.

### 6. A finding with an empty place

**A finding with an empty place corresponds to its one candidate, only where
that candidate has no other candidate.** The finding has one candidate where
the other assessment holds exactly one finding that is compatible with it
(rule 4). For an empty place, compatible means that the key relation holds and
that the mechanisms are not distinct: this rule takes the place of the place
test. The two are then an accepted pair of the type `one-to-one`.

**In each other case, the group takes its type from rule 5, and a group that
holds an empty place with two or more occurrences on one side is
`ambiguous`.** A stated place is stronger evidence than an empty place.

**With two or more candidates, the group is ambiguous.** The function reports
the group as ambiguous, and it pairs none of its findings.

**For this rule, the function counts the candidates over the whole
assessments, before any accepted pair leaves the set.** The function counts
the candidates of an empty place over the whole other assessment, and the
other candidates of its one candidate over the whole assessment of the empty
place. The single-best step of rule 4 counts again over what is left after
each accepted pair.

Five short cases, each for one unit with mechanisms that are not distinct:

| Earlier | Later | Result |
| --- | --- | --- |
| E1 with an empty place, E2 at {a} | L1 at {a} | L1 has a second candidate, E2, so this rule does not accept E1–L1. E2 and L1 are an accepted pair by their stated place (rule 4), and E1 is left alone as `gone`. |
| E1 and E3, each with an empty place | L1 | L1 has two candidates, so this rule accepts no pair. The group of E1, E3 and L1 holds an empty place with two occurrences on one side, so it is `ambiguous`. |
| E1 with an empty place | L1 with an empty place, L2 at {a} | E1 has two candidates, L1 and L2, so the group of E1, L1 and L2 is `ambiguous`. |
| E1 with an empty place, E2 at {a}, E3 at {b} | L1 at {a}, L2 at {b} | E2–L1 and E3–L2 are accepted pairs (rule 4). E1 had two candidates, and both are in accepted pairs, so E1 is left alone as `gone` (rule 5). |
| E1 with an empty place, E2 at {a,b} | L1 at {a}, L2 at {a,b} | E2 and L2 are an accepted pair (rule 4). E1 has two candidates, L1 and L2, so this rule does not accept E1–L1, and the group of E1 and L1 is `ambiguous` (rule 5). |

A longer example, for one unit with mechanisms that are not distinct: the
earlier assessment holds E1 with an empty place and E2 at {a}, and the later
assessment holds L1 at {a} and L2 at {b}.

- E1 is compatible with L1 and with L2 (rule 6). E2 is compatible with L1,
  and not with L2, because {a} and {b} share no element.
- E2 and L1 are each the single best partner of the other, so they are an
  accepted pair of the type `one-to-one` (rule 4).
- E1 has two candidates, L1 and L2, so E1 is ambiguous.
- The group that remains is the connected component of E1 and L2 (rule 5). It
  holds an empty place with two candidates, so its type is `ambiguous`. L2 is
  in that group, and it is not `new`.
- The function reports the ambiguous group with E1, L2 and the candidates of
  E1: L1 and L2.

The reason: a catalog Claim with no element is an ordinary case (ADR 0097). A
rule that pairs an empty place with each place of its unit can make a split
from a place that nobody stated. A rule that pairs an empty place only with
another empty place loses each pair where one run names the element and the
other run does not.

### 7. What `report_changes` shows

**`report_changes` gets a fifth value, `ambiguous`.** The page shows it in the
same form as the other four values.

**The page changes in two places under this ADR:** the value `ambiguous`, and
the words of a merge row that reads `changed`. Such a row holds no single
verdict before, so it gets a line of its own, such as "merged; {after}".
`CHANGE_LINES` and `MERGE_LINE` in `webapp/page_words.py` give the exact
words.

**A row of an accepted pair compares the verdict of the later finding with the
verdict of its single best earlier partner.**

- An accepted pair (`one-to-one`) gives one row.
- A split gives one row for each later finding. A split has one earlier
  finding, so the verdict before of each row is the verdict of that finding.
- A row of an accepted pair or of a split is `changed` only where the verdict
  differs, and `unchanged` where the verdict is the same.
- A merge gives one row for the later finding. The row is `unchanged` where
  each earlier verdict equals the later verdict, and `changed` in each other
  case. The row holds no single verdict before, and a `changed` merge row
  shows the merge line.
- So `changed` keeps its one meaning: a verdict moved.
- An ambiguous group gives one row for each later finding, with the value
  `ambiguous`, with no verdict before and with no verdict after.
- `new` and `gone` keep their present meaning.

**The type of the group stays in the data that the function returns.** A row
of `report_changes` does not show it.

Today `Change` in `katra.report_changes` is
`Literal["new", "unchanged", "changed", "gone", "ambiguous"]`, and
`CHANGE_LINES` in `webapp/page_words.py` gives the words of each value.
`CHANGE_LINES["changed"]` is `"{before} → {after}"`, and
`CHANGE_LINES["ambiguous"]` is `"match unclear"`. For a `changed` row whose
`merged` is true, `change_line` gives `MERGE_LINE`, `"merged → {after}"`.
`change_line` fills a line only with the verdicts that are not `None`.
`FindingChange` holds one claim ID, one verdict before, one verdict after and
`merged`.

### 8. How a scorer pairs and counts

**The scorer of a package with an open claim set keeps its two stages, as two
calls of the function.** The first call reads the own readings of each
reference claim. The second call reads the ruled readings over only the
references and the drafts that the first call left alone, as `gone` or `new`.
A ruled reading never moves a pair of the first stage. An ambiguous group of
the first stage stays ambiguous.

**The must-find order goes**, because the single best partner has no order.

**The channel test stays inside the matcher of a package with an open claim
set.** The matcher also serves the collision rule of the calibration, the
agreement scoreboard, the near misses and the losses, and one matcher has one
form. The function applies the mechanism test too. A reference claim holds no
control, so the two tests give the same pairs.

**In the second call, the place and the channels of a reference are the union
over its ruled readings. A reference stays one occurrence.**

**The scorer of a catalog package calls the function once, with the equality
of the unit** (rule 3). It has no second stage.

**The function serves the applicability figure of a catalog scorer.** The
disposition and yield rows keep their join by requirement, because a block
and a case each hold one item for each requirement. Today
`applicability.score_case` builds the three rows with `score_applicability`,
`score_dispositions` and `score_yield`.

**The scorer of a catalog package keeps its deferral path beside the
function.** A scope entry with the state `needs-other-evidence` still counts
its unit as applied. The function pairs only the Claims.

**For a scorer, the references are the earlier side and the drafts are the
later side.**

**A scorer gives the function only the Claims that its figure counts, as both
scorers do today** (rule 3):

- The scorer of a catalog package gives each Claim whose verdict is in
  `APPLIES`.
- The scorer of a package with an open claim set gives the array that it reads
  today, `block.claims` (`bundle.stride_threats`).
- The pass over the drafts before the critic gives each merged draft
  (`critic_yield.score_case_with_yield` with `merged_drafts`). A draft has no
  verdict, and the figure of that pass counts each draft.

A Claim that the scorer leaves out is not an occurrence of the call. So a
reference whose only match is a rejected Claim is `gone`, and the deferral
path of a catalog scorer applies to it as today.

**The cost: the data that the function returns does not show a pair of a
reference and a Claim that the caller left out.**

**A scorer counts each reference by its group:**

- A reference in a one-to-one pair counts as found.
- A reference in a split counts as found, and each draft of the split counts as
  one finding, where the scorer reports precision.
- In a merge, each reference counts as found, and the draft counts once in the
  count of findings, where the scorer reports precision.
- A reference in an ambiguous group counts as missed.
- A reference that is still `gone` after the last call counts as missed,
  unless the deferral path of a catalog scorer counts its unit as applied.

**The catalog scorer has the cell `unpaired`: a Claim on an expected
requirement that pairs with no reference. It counts against precision, and it
stays out of `over_applied` and out of the promotion list.**

**The pair figures (the agreement of the elements and the severity) count each
pair of a split or a merge once.**

**The scorer reports the number of ambiguous references beside its main
figure:** reference coverage for a package with an open claim set, and recall
for a catalog package.

**A scorer gives each draft its status by its group:**

- Each draft of an ambiguous group counts as one finding, where the scorer
  reports precision. Its
  status comes from the votes of the ledger, by the path of an unmatched draft
  today (`_status_of_unmatched`, `Ledger.verdicts_for`), and that path goes
  through the correspondence function (rule 9).
- A draft that is left alone as `new` keeps the present path of an unmatched
  draft.
- A draft of an accepted pair, a split or a merge is a matched draft, and it
  takes no status from the path of an unmatched draft.

Today the `CaseScore` of `score_case` in `evals/harness/scorer.py` reports
reference coverage, must-find coverage and expected coverage, and no recall
and no precision.
`applicability.score_case` takes no matcher. Its `ApplicabilityScore` reports
recall, must-find recall and precision. `score_applicability` counts each unit
of a `needs-other-evidence` scope entry as applied (`deferred_units`), and
`matched_by_deferral` lists each reference that it matches so.
`applied_requirements` counts a Claim as applied only where its verdict is in
`APPLIES` (`confirmed` or `needs-info`), and it counts each other Claim that
rules on its unit as rejected.

### 9. The time order of the ledger serves a correction only

**The time order of the ledger stays only for a correction.** A later vote of
one voter replaces the earlier vote of that voter on the same finding.

**Which finding a vote answers goes through the correspondence function.**
Where that correspondence is ambiguous, the finding is ambiguous, and no vote
answers for it.

The maintainer ruled the rest of this rule on 2026-12-26
([#2963](https://github.com/mstarks01/katra/issues/2963)):

- **Each voter is one assessment.** The code calls the function once for each
  voter. The vote of one voter never takes a finding from the vote of another
  voter.
- **A vote answers each finding of a split.** Where one vote corresponds to two
  or more findings, the vote answers each of them.
- **In a merge, the later vote answers.** Where two live votes of one voter
  correspond to one finding, the later vote answers.
- **The correction goes through the function.** The ledger compares each new
  vote with the live votes of the same voter, in the order of the file. A
  vote that corresponds to an earlier vote replaces it.
- **A duplicate inside one assessment stays outside the function.** Two
  occurrences of one assessment join where their keys are equal and their
  mechanisms are not distinct (ADR 0060). A group is a connected component of
  those joins.
- **A group over more than two assessments comes from pairwise calls.** The
  pool of the voters, the count of findings that two voters both voted on and
  the review queue over two or more runs call the function for each pair of
  sides. A one-to-one pair, a split and a merge join their occurrences, and a
  group is a connected component of the joins. An ambiguous correspondence
  joins nothing.
- **A mark of a Case Sitting is not a vote of this rule.** A mark names one
  reference claim in one assessment by its current key.

`Ledger.current` and `Ledger.verdicts_for` apply the first four rulings.
`ledger.finding_groups` applies the fifth and the sixth ruling.

### 10. A correspondence never decides coverage

**A correspondence of two findings between assessments never implies that a
Control covers each affected place** (rule 10 of the statement of record).
Coverage keeps its exact check of the unit and its present scope policy (ADR
0172). `katra.job_controls.covering_rows` stays the one reader of coverage.

A link to a catalog never moves a finding out of the active set. A Control row
still moves each finding that it covers to `mitigated_claims` (ADR 0172), and a
correspondence never does. The
correspondence gives no value to a verdict, to a status or to the active set of
findings. Experiment 33 found that `covering_rows` and `mitigated` give the
same result before and after each design that it compared.

### 11. The order of the code changes

**The code comes in a sequence of pull requests. Each one merges before the
next one starts:**

1. the pure function, with tests that permute its inputs, and a test that
   each occurrence is in exactly one accepted pair or in one typed group;
2. `report_changes`;
3. the ledger and the review queue;
4. the scorers, after the offline re-scores of rule 12 of this ADR. The
   channel test stays inside the matcher of a package with an open claim set,
   because one matcher serves the scorer and four other readers, and the
   function applies the mechanism test too (rule 8);
5. the new fingerprint version, with a preview of which votes move and a check
   of the aliases of the sittings;
6. `docs/agents/claim-identity.md`, the docstrings of
   `evals/harness/fingerprint.py`, and each other text that the part
   "Consequences" names.

The reason for this order: the new fingerprint comes last. If the fingerprint
drops the place before the ledger compares the place beside the key, the
ledger joins two occurrences of one unit at two places into one finding.

### 12. Offline re-scores before the scorer changes

**An offline re-score of the four sealed Baselines runs before the change to
the scorer of a package with an open claim set merges.**

**A second offline re-score runs for the scorer of a catalog package, over the
tracked inputs of that package, before the change to that scorer merges.**
Where no tracked input can be scored, that scorer change merges with its tests
only, and its effect is not measured.

For each re-score: each match that moves is a row of the experiment ledger. No
published figure changes. A large move comes back to the maintainer as a new
decision before the scorer change merges.

Today no tracked file holds a Report or a draft of the catalog package. The 54
tracked Reports under `evals/` are the 52 Reports of the four Baselines and the
two Reports of `evals/experiments/QA-2026-10-11-01`, and each holds STRIDE
only. The 214 files under `evals/emissions/` that name the catalog package are
sweep artifacts: they hold the scores of a sweep and no Claim. The corpus holds
the 151 ASVS reference claims, which are one side of a score only. So on
today's tree the second re-score has no input, and the fallback applies.

## What rule 2 costs

**The catalog package gets a new fingerprint version.** Version 7 is the
first version that `fingerprint` computes with no folded targets
(`HASHES_PLACE`). `Components` keeps its `targets` field. The correspondence
reads the place from it.

**Version 5 is not computable.** The key of each Case Sitting mark uses the
current version of its framework, and `check_marks` in
`evals/harness/sitting.py` refuses a mark under any other key.

The stored records, counted on the tracked files:

| Record | Version 5 values of a catalog Claim |
| --- | --- |
| Case Sitting marks in `evals/review/submissions` | 0. Each mark of a catalog Claim is keyed at version 7. A mark stores its key only. |
| Votes in `evals/review/votes` | 0. Each of the 286 votes is a STRIDE vote at version 6. |
| Sealed Baselines in `evals/baselines` | 0. Each of the four Baselines selects STRIDE only. |
| ASVS reference claims of the corpus | 151 claims. No two share a case and a requirement, so no two get one key under a version with no place. |

So `ledger.rekey` moves no vote for rule 2, and rule 2 alone moves no
figure of a sealed Baseline.

**A re-score is a record of its own.** `run.py score` reads the code and the
**Ledger** of today over the saved reports of a sweep. A figure of a sealed
Baseline holds the votes and the code at the seal
([`evals/baselines/README.md`](../../evals/baselines/README.md)). A re-score that
reads another rule measures the rule change, not a change of quality. The
single best partner of rule 4 can change which pairs the STRIDE scorer takes,
and how many. Rule 12 of this ADR says how the re-scores run.

## Considered options

- **Keep equality of place at version 5.** Rejected: it contradicts rule 12 of the
  statement of record,
  and it splits 755 of 1,763 run-to-run pairs of one requirement (test 23,
  local).
- **Put the overlap of place into the key.** Rejected: overlap is not
  transitive, so no key and no fingerprint can hold it.
- **Drop the scope with the place.** Rejected: the scope names the System
  Model, and not a place in it.
- **Keep the first match in report order.** Rejected: the result depends on
  order, and an ambiguous case stays hidden. 985 of 1,000 shuffles of the
  synthetic cases of experiment 33 gave another result.
- **A maximum match with a tie-break.** Rejected: it gives one result in each
  order only through the tie-break, and it fell back to a claim ID 322 times
  over the local STRIDE runs of experiment 33, which are not in git.
- **Connected components with no single-best step first.** Rejected: it
  reported up to 74% of a coarse proxy as ambiguous in experiment 33. The
  proxies of experiment 33 read local runs that are not in git.
- **A pair needs the best score at both ends, and each other group is
  ambiguous.** Rejected: it reports each split and each merge as ambiguous.
- **An empty place corresponds to each place of its unit.** Rejected: it can
  make a split from a place that nobody stated.
- **An empty place corresponds only to another empty place.** Rejected: it
  loses each pair where one run names the element and the other does not.

## Consequences

- `katra.correspondence.correspond` computes the correspondence.
  `report_changes`, the ledger and the two scorers call it. Version 7 of the
  fingerprint keys a catalog Claim.
- The place of a catalog Claim stays on each stored vote in `Components`, and
  it leaves the hash.
- `docs/agents/claim-identity.md`, `evals/VOTING.md`, `evals/harness/fingerprint.py`
  and the texts of `tests/test_asvs.py` and `tests/test_framework_neutrality.py`
  state that the key of a catalog Claim holds no place. The scope names the
  System Model, and not a place in it. The place of a Claim is its elements
  only.
- The place of a Claim is not the place of an assertion row
  (`assertions.place_identity`, ADR 0180), which holds a scope.
- A reader of `report_changes` sees an ambiguous group. A row of a split or a
  merge reads `changed` only where a verdict moved, and a `changed` merge row
  has words of its own.
- No coverage, no verdict and no active set moves from a correspondence.
- The data that the function returns does not show a pair of a reference and
  a Claim that a scorer left out of its input (rule 8).
- The rows of a catalog scorer can read one reference in two ways. Only the
  applicability figure applies the place test. So for a reference at {a} and a
  confirmed Claim on its unit at {b}, the reference counts as missed in recall,
  and the disposition row judges the disposition correct.
- **The comparison of a follow-up Report grows with the square of the number
  of findings under one key.** `report_changes` calls `correspond`, which
  compares each pair of findings under one key. Measured on 2026-12-26: the
  158 pairs of tracked Reports took 0.58 ms at the median and 0.86 ms at the
  longest, 2,400 Claims under distinct keys took 0.75 s, and 6 lanes with 400
  Claims each under one key took 7 to 8 s.
  [#2966](https://github.com/mstarks01/katra/issues/2966) holds the table,
  with the figures before this ADR. A page build holds one of the two shared
  build slots while it runs, and only the job of the owner can make the last
  shape, through the output of a model. The maintainer accepted the cost on
  2026-12-26. The comparison is computed on each read and not stored. Two
  conditions open the question again: a real Report comes near the last
  shape, or a page build of a follow-up job reaches its deadline.

## Framework parity

Each rule is a property of a package, and not of its name:

- **A package whose Claims carry a catalog identifier** keys a Claim by its
  unit. Its fingerprint holds no place, and the correspondence compares the
  place beside the key. ASVS is such a package today.
- **The place test adds nothing to an equal key, because the key holds the
  place. The function still ranks two candidates by the overlap of their
  places.** A package whose key holds its place keeps its key and its
  fingerprint. `report_changes` calls the correspondence
  function for its findings too. The function applies the mechanism test of
  ADR 0060 beside its key (rule 3). STRIDE is such a package today.
- **A scorer gives the matcher of its package** as the key relation, so each
  package keeps its own rule for a draft against a reference claim. For a
  catalog package, the matcher is the equality of the unit.

## Licensing

Nothing here reproduces a governed sentence. The vocabulary is this
repository's.
