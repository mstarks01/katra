# Which outside vocabularies katra should reuse for corporate standards (#3159)

**Question.** Katra must take in corporate standards. Which outside concepts, if any,
should it reuse, so that the typed graph stays small and each conclusion stays traceable?

**This file records evidence and a recommendation. It rules nothing.** It follows
[`framework-relationships.md`](framework-relationships.md) (#2913) and
[`system-model-evolution.md`](system-model-evolution.md) (#483).

**All results are provisional.** No person reviewed a mapping or an expected answer. Two
blind readers marked the expected answers and a third reader checked the mappings. All
three were automated sub-tasks. Both corporate standards are synthetic.

## Recommendation

**Keep katra's own terms and link each clause of a corporate standard directly to
requirements. Add no vocabulary layer. Use OSCAL at the import and export boundary only.**

| Resource | Recommendation | Smallest useful part | Gain over katra's own terms | Limit that the test showed |
| --- | --- | --- | --- | --- |
| MITRE D3FEND | Defer | None now. `docs/standards-links.toml` stays a reference for people | None: 0 more expected links, 6 more wrong ones | Its accepted terms add no correct link to the local rows |
| Unified Cyber Ontology | Retain local terms | None | Not measured: it has too few matching terms to test | 7 of 19 concepts have no term, among them a data store, a trust boundary and a scope |
| W3C PROV-O | Retain local terms | Six property names, if an export needs them | None: katra already keeps the trail | No term for 8 of the 13 fields of an Assertion, for a dispute, or for "usable now" |
| W3C SKOS | Retain local terms | None. The three fits of the links file already have the meaning of its mapping relations | None | One shared concept made 4 of 4 different requirement pairs look equal |
| NIST OSCAL | Adopt selectively, for interchange | Catalog and profile: ID, title, statement, parameters, selection | Not a vocabulary. 40 of 40 clauses came back equal | 15 of 46 parameter values are not in the clause text, so a new value does not change the text |
| Data Privacy Vocabulary | Defer until a package reads privacy facts | Names for new privacy facts, as ADR 0182 rules | 2 more expected links, 2 more wrong ones | Direct links found the same 2, and 4 others |

**The case against this recommendation.** The external layer has one real strength. 6 of
the 24 held-out clauses have no local term, and an external term fits 5 of them. If each
proposed row counts, also the refused ones, the external layer finds 44 of the 45 expected
links and the direct links find 42. A person who reviews the refused rows could move the
result. Even then the gain is 4.4 points, below the 5 points that the criteria ask for, and
the precision is lower.

## What earlier work already answered

| Evidence | State |
| --- | --- |
| Tests 3 to 6 of #2913: size, fit, release drift and typing stability of D3FEND | Reused, not repeated |
| Tests 7 to 9 of #2913, and the table from a predicate to an 800-53 control | Reused. The table chose 29 of the 44 controls of the pool |
| Test 15 of #2913: an OSCAL loader over 800-53 and an example standard | Its script was never in the repository. The probe holds a new, smaller loader |
| `docs/standards-links.toml` (#3105): a draft link from each local term to D3FEND, the Data Privacy Vocabulary and CycloneDX | Reused as the external layer. CycloneDX is left out, because the issue does not list it |
| The sheet of 80 pairs that a person was to mark | No person marked it, so it gives no figure |

## Method

**Two arms on the same graphs.** Both arms hold the same local rows. Arm A adds direct links
from a clause to a requirement. Arm B adds links to external terms instead. Two units are
linked where they share a term.

**The inputs** are in `ontology-alignment-fixtures.json`, with the version, address, licence
and SHA-256 of each release.

| Input | Count | How it was chosen |
| --- | ---: | --- |
| NIST SP 800-53 Rev 5 controls | 44 | The 29 controls of the earlier table, then 15 of the moderate baseline by hash order |
| ASVS 5.0.0 requirements | 40 | Ten chapters that a design can speak to, 4 of each by hash order |
| Onboarding standard | 16 clauses | Written by the author. It tunes the word matcher |
| Held-out standard | 24 clauses | Written by a separate sub-task that saw no vocabulary and no pool |
| Negative cases and pairs | 22 and 5 | Written by the author from the list of the issue |

**The order of work.** The pool mappings, the cases and the criteria were frozen by hash.
Then the author opened the held-out standard and wrote its rows. The marks existed before
the freeze, and the author opened them after the rows were written. The baseline commit is
`6bec2d253`.

**The budget.** For each held-out clause, at most 3 direct links in arm A and at most 3
external terms in arm B. The author wrote 42 and 48, and the second reader accepted 36 and 29.

**An accepted row** has two readers. For a local row, both wrote it without sight of the
other. For an external or a direct row, the second reader accepted the author's proposal.

**An expected link** is one that both blind readers gave: 45 links. One reader alone gave 5
more, and these count for neither figure. The two readers gave the same relation for 41 of
the 45.

**What changed after the freeze.** The probe got corrections to its imports and to the small
system of the cases. It also got the arms for one resource, the arms that count each
proposed row, the interval and the counts by section. No mapping, mark, case or criterion
changed.

## Results: links from the held-out standard

| Arm | Precision | Recall |
| --- | ---: | ---: |
| Before any row: words of local terms (A) | 10 of 31 (32%) | 10 of 45 (22%) |
| Before any row: words of local and external names (B) | 5 of 15 (33%) | 5 of 45 (11%) |
| Before any row: the same with the external definitions (B) | 9 of 30 (30%) | 9 of 45 (20%) |
| Local rows only, in both arms | 33 of 52 (63%) | 33 of 45 (73%) |
| **A: local rows and direct links** | **39 of 58 (67%)** | **39 of 45 (87%)** |
| **B: local rows and external terms** | **35 of 62 (56%)** | **35 of 45 (78%)** |
| A: direct links alone | 35 of 36 (97%) | 35 of 45 (78%) |
| B: external terms alone | 25 of 36 (69%) | 25 of 45 (56%) |
| B with D3FEND terms only | 33 of 58 (57%) | 33 of 45 (73%) |
| B with Data Privacy Vocabulary terms only | 35 of 56 (62%) | 35 of 45 (78%) |
| B with each fit of the links file too | 35 of 95 (37%) | 35 of 45 (78%) |
| B with the 800-53 links that D3FEND publishes too | 36 of 63 (57%) | 36 of 45 (80%) |

**Arm B fails the criteria.** They asked for 5 points more recall at a loss of at most 2
points of precision. Arm B has 9 points less recall and 11 points less precision. The 95%
intervals, over the clauses, are 2 to 18 points less recall and 5 to 17 less precision.

**How much the second read decides.** The second reader refused 14 external terms because
they name only one part of a clause. It did not refuse a direct link for that reason, so
this rule favours arm A.

| Rows that count | A | B |
| --- | --- | --- |
| Accepted rows, and also the refused external rows of the clauses | no change | 36 of 71, 36 of 45 |
| Each proposed row, in the pool too | 42 of 87, 42 of 45 | 44 of 100, 44 of 45 |

In the last row, arm B finds 0 to 10 points more and is 0 to 7 points less precise (95%).

**Reading.**

- A direct link is the best single source here. One wrong link in 36 is a low cost, and a
  person can check it against two texts.
- A shared term is a weak link. Both arms take 19 wrong links from the local rows, because
  one local term covers several requirements.
- No arm can take in a second standard without new rows. The word matcher finds at most 22%.
- **Reuse.** The second standard needed no new local term. 12 of the external terms that the
  author proposed for it were new to the tables.
- **By domain,** the arms differ on identity (3 and 2 of 4), access (10 and 9 of 13) and
  personal data (3 and 1 of 3). They agree elsewhere.
- **Unmapped.** 6 of 24 clauses and 41 of 84 pool requirements have no accepted local term.
  The six clauses are about governance, training, purpose, retention and suppliers, which the
  graph leaves out on purpose. An external term gives them a name. No fact of a system
  answers them.
- **Ambiguous.** Both readers marked the same one clause of 24.

## Results: the negative cases

Both readers marked all 22 cases alike. The rule of the probe gives nine states, and none
of them says "satisfied".

| Arm | Cases with the expected state | Evidence that the case does not support |
| --- | ---: | --- |
| A | 22 of 22 | None |
| B, exact fits only | 21 of 22 | N19 |
| B, each fit | 19 of 22 | N18, N19, N20 |

- **N19.** The store is encrypted, and the requirement is about its backups. Both reach
  `EncryptionAtRest`, so arm B took the encryption of the store as evidence for the backups.
- **N18.** A rotated key became evidence that the key can be withdrawn, through
  `CredentialManagement`.
- **N20.** Narrow roles became evidence for a check of ownership, through `AccessControlMethod`.

**Arm B therefore fails the first gate.** An arm B that also keeps the fit on the side of the
requirement would refuse these three. It would then give the answers of arm A and add nothing.

**In the corpus,** 39 of 202 settled facts would answer for another predicate if each fit
counted. With exact fits only, none would.

**Limits.** The author wrote the cases and the rule, so 22 of 22 shows that arm A can hold
these distinctions. It does not show how often a real standard breaks them. Staging against
production, a policy against a fact, a missing threshold, an exception and unknown
applicability gave the expected state in each arm.

## Results: one resource at a time

**D3FEND.** 35 of 55 predicates have a link to D3FEND or the Data Privacy Vocabulary. Only 3
links are exact. Its links to 800-53 add one correct control and no wrong one.

**Unified Cyber Ontology 1.5.0.** It describes things that an investigator observed. Its
`Process` is a process of an operating system, and its `NetworkFlow` is traffic that
occurred. Of 19 concepts, 2 match exactly (a credential and a typed relationship), 8 are
broader, 2 are narrower and 7 have no term. 29 of its class names are also names of D3FEND
artifacts, and neither release refers to the other. The author chose these matches, and no
second reader checked them.

**PROV-O.** The probe traced a corrected fact. The trail goes from the finding to the
corrected fact, to the first reading, to the source. PROV-O holds the origin, the quote, the
premises, the value and the assessor. It has no term for the scope, the basis, the
assessment or the reason of an unknown. The graph API already gives both observations and
says that only the corrected one is usable.

**SKOS.** The three fits map to `exactMatch`, `broadMatch` and `narrowMatch`, and the
direction survives a turn. `exactMatch` is transitive. Today no two predicates share an exact
term, so it merges nothing. A second exact link to one term would make two local terms equal
with no reviewer. 32 pairs of local terms share a term by some fit.

**OSCAL 1.2.3.** Both standards came back equal, with IDs, order, wording, parameters,
applicability and exceptions. The catalogs and the profiles are valid against the published
schemas. One name pattern of each schema was skipped, because Python cannot read it. Two
limits matter:

- Applicability and exceptions travel as properties in an own namespace. Another OSCAL tool
  keeps them and does not understand them.
- A profile changes a parameter, and the statement changes only where the text holds the
  parameter. 15 of 46 values are not in the text word for word. An import must refuse or
  report such a value, or a tailored clause shows the old number.

**Data Privacy Vocabulary 2.3.** It names a purpose, a recipient, a retention period and an
erasure rule. Katra has no predicate for a purpose, a retention period or a recipient, and no
package reads one. The vocabulary gives 2 correct links that the local rows miss: retention
to SI-12, and the review of suppliers to SR-6. It also gives 2 wrong ones. On personal data
it finds 1 of the 3 expected links, the local rows find none, and the direct links find all 3.

## Results: maintenance

**The replay** goes from D3FEND 1.3.0 to 1.6.0. The release removed 4 terms, deprecated 32
and changed the parents of 103. Of the 39 terms in use, one needs a review:
`ContentFiltering` has a new definition, and one row uses it. No row uses a removed term.
`NetworkService`, which the release removed, is in the replay to show that it reports a
removal.

**The old result stays reproducible,** because the fixture file pins the extract of each
release. The Unified Cyber Ontology added 3 terms from 1.4.0 to 1.5.0 and removed none. None
of the terms in use changed.

**The cost.** All the link arms together take about 1 s and 1 MB of memory. A read of the
D3FEND release with the other checks takes 0.5 s and 26 MB. So the reason to defer is not the run time. It is the
review of each row, the wrong links and the release checks.

**Reviewer effort** is counted in rows and not in time. The second reader gave 42 verdicts
for arm A and 48 for arm B on the held-out standard. Arm B also needs the 92 external rows
of the pool.

## The gates

| Gate | A | B |
| --- | --- | --- |
| No evidence that the readers refused | Holds | Fails (N19) |
| No fact of another environment or element | Holds | Holds |
| No changed observation, and no changed file under `src`, `frameworks` or `evals` | Holds | Holds |

STRIDE and ASVS results cannot change, because this work changes no file that a job reads.

**Trace.** All 102 accepted rows of the held-out standard hold the exact wording of their
clause and its ID. A compound clause has one row for each obligation: 9 of the 24 clauses
have three or more passages.

## What this does not measure

- **Extraction.** Both arms read saved graphs. No figure says how well a model finds a fact.
- **A real corporate standard.** The held-out text is synthetic, and one standard is a small
  sample. The clauses are independent of the vocabulary. The author who wrote the rows knew
  both arms.
- **A person's judgement.** A person can change an expected link or a verdict. The
  sensitivity table shows that the verdicts matter.

## What would change the recommendation

- A person marks the held-out links and finds that arm B gains 5 points or more.
- A Framework Package reads privacy facts. Then the Data Privacy Vocabulary has a consumer,
  and #170 is the place for it.
- An auditor or a customer asks for an export in PROV-O.
- A framework needs operational defences as its units. D3FEND names those.

## Follow-up work that this evidence supports

This record opens no ticket. One piece of work is justified when katra gets its first
corporate standard: an OSCAL import of catalogs and profiles that reports a parameter value
missing from its text. A direct crosswalk would store the relation, the exact passage, the
known loss and the reviewer of each row, as the rows here do. #473 can use the direct links
and the local terms, and needs no outside vocabulary.

## Licensing

These files hold identifiers of each standard and none of their definitions.

- **ASVS and NIST SP 800-53:** requirement IDs, and a hash of each text.
- **D3FEND, the Data Privacy Vocabulary, the Unified Cyber Ontology, PROV-O and SKOS:** term
  names, parents and hashes. The fixture file names the licence of each.
- **The two corporate standards:** synthetic, written for this record.

## Provenance

All work has the date 2026-12-30. It used no paid model call.

| File | What it holds |
| --- | --- |
| `probe_ontology_alignment.py` | The comparison |
| `ontology-alignment-fixtures.json` | The releases, the criteria, the hashes of the freeze, both standards, the cases and the extracts |
| `ontology-alignment-crosswalk.json` | Each mapping row, with its relation, passage, loss and status |
| `ontology-alignment-marks.json` | The answers of the two blind readers |
| `ontology-alignment-results.json` | Each figure, with expected and actual links for each clause |

Recompute and compare, offline:

```
KATRA_OFFLINE=1 uv run python docs/research/probe_ontology_alignment.py --check
```

`--sources <folder>` adds the checksums, the OSCAL schemas and the matcher with the external
definitions. It reads the releases that the fixture file names.

One figure has no script: the 29 class names that the Unified Cyber Ontology and D3FEND
share.
