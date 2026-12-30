# What a mapping says about two obligations (#3159, first follow-up)

**Question.** A mapping links a clause of a corporate standard to a public requirement. Can it
also say safely how the two compare, for example "equal" or "a part of"?

**This file records evidence and a recommendation. It rules nothing.** It answers part 1 of the
[follow-up request](https://github.com/mstarks01/katra/issues/3159#issuecomment-8230296914),
and it corrects the reading of [`ontology-alignment.md`](ontology-alignment.md).

**All results are provisional.** Each reader was an automated sub-task. No person has marked a
pair yet. A private marking page of the maintainer holds 38 pairs for that.

## Answer

**No. Store a link as "related, for review", with the exact passage on each side. Let no tool
draw a conclusion from a stored relation.**

- **The relations of the first round were wrong.** The author's rows gave the relation of both
  readers for 6 of 31 links. The three rows that said "equal" were all wrong.
- **A wrong relation does harm.** The rows allow 33 conclusions such as "the requirement is met,
  so the clause is met". The readers' labels do not support 25 of the 33.
- **Common instructions make the readers agree, and leave little to say.** With one set of
  rules, two readers agree on 51 of 55 pairs. But 47 of the 55 are "they overlap", which has
  no direction and allows no conclusion.
- **On a real standard, direct links still do best** at one budget, and an outside vocabulary
  again fails the criterion.

## A correction to the first record

`ontology-alignment.md` says that two readers gave the same relation for 41 of 45 pairs. That is
the agreement of the readers with each other. The record did not compare the author's rows with
them. This is that comparison, for the 35 accepted direct links that both readers also gave:

| Row says | Readers: intersects | Readers: subset | Readers: superset |
| --- | ---: | ---: | ---: |
| equal | 0 | 1 | 2 |
| subset | 19 | 3 | 0 |
| superset | 3 | 0 | 2 |
| intersects | 1 | 0 | 0 |

The readers differ from each other on the other 4. No row has the direction reversed.

**A possible cause.** The first instructions did not say whether to compare the whole clause or
one passage, and the author wrote each row beside one passage. The later passage labels
support this in part: they match 11 of 27 rows, and one of the three "equal" rows. The scores
for finding a pair do not change.

**The harm.** A relation lets a tool move a conclusion from the requirement to the clause:

| Conclusion that a row allows | Allowed | Not supported by the readers |
| --- | ---: | ---: |
| The requirement is met, so the clause is met (equal, subset) | 25 | 21 |
| The requirement is broken, so the clause is broken (equal, superset) | 8 | 4 |

30 of the 31 pairs allow a conclusion, and 25 allow one that the readers do not support. The
results file lists the 25. For example, the row BFS-6.3 to SI-2 says "subset". SI-2 lets the
organization choose the period for an update, and the clause demands 7 days for a critical
fix. A system that meets SI-2 with a period of 30 days would count as one that meets the
clause. "Not supported" means that the conclusion does not follow. It does not mean that the
system breaks the clause.

**Applicability was not scored.** A relation of the whole texts includes the scope, by rule 2 of
the instructions. No label says separately whether a wrong scope caused a wrong relation.

## Method

**The common instructions** are in `mapping-relations-data.json`. They fix the direction, the
unit (the whole clause against the whole requirement), and the rules for scope, thresholds,
exceptions, conditions, and a duty to write a document. One shared duty is enough for a link,
and the rule is the same for a requirement and for a term of a vocabulary. Each row also names
the closest passages and the relation of those passages alone.

**The order of work.** The instructions and the criteria were frozen by hash. Then two new
readers marked 55 pairs of the synthetic standard. One read each pair as clause and requirement,
and the other as requirement and clause.

**The real standard** is the security guidance of the United Kingdom's Ministry of Justice. A
real organization uses it, and it is public under the Open Government Licence v3.0. It is a
government department and not a company. The author chose 16 documents by title. A fixed rule
drew 28 clauses from 15 of them, and one document had no clause that fits the rule. The
author wrote the rows after the freeze, and opened the marks of the readers last. The mapping
reader judged the synthetic standard again after the first scores of the real one.

## Results: the relation

| Measure, with the common instructions | Result |
| --- | ---: |
| Both readers give one relation, one of them in reverse | 51 of 55 |
| Of those, "intersects" or "none", which have no direction | 50 |
| Pairs where a reader gave a direction, and the other gave its mirror | 1 of 4 |
| Same relation for the closest passages, which each reader chose | 42 of 55 |
| Passage pairs where a reader gave a direction, and the other gave its mirror | 19 of 31 |
| Pairs where both readers chose the same passages | 22 of 55 |
| Pairs that a reader marked unsure | 14 and 9 |
| The author's first rows against these labels | 4 of 33 |

**The three "equal" rows.** Two of them become "intersects". On the third, BFS-7.1 to V16.2.1,
one reader says "intersects" and the other says "superset". For BFS-4.1 and V12.3.2, both
readers call the closest passages equal.

**The test in reverse settles little.** The request asks whether a turn swaps subset and
superset. Only 4 whole pairs have a direction, so the whole texts cannot answer it. For the
passages, the swap holds in 19 of 31 pairs.

**Reading.**

- A real clause holds several duties, so it nearly always overlaps a requirement and seldom
  equals it. "Intersects" is the honest value, and it allows no conclusion.
- The relation of two passages says more: 20 of 55 pairs have a passage relation other than
  "intersects" or "none" that both readers gave. The readers agree on it less often. It is the
  part to ask a person about.
- The criterion for a relation that may drive a conclusion was 95% of the directed rows. The
  first rows reach 1 of 30 with the common instructions.

**After the instructions, the author did better and not well.** On the real standard, the
author's relation matches both readers for 15 of 22 links, and the mapping reader's for 21 of
22. Neither reader supports any of the author's 5 directed rows. Each one would let a tool
conclude that the clause is met.

## Results: the real standard

Two blind readers gave 32 expected links. One reader alone gave 3 more, which count for
nothing. The two gave the same relation for each of the 32: 30 "intersects" and 2 "subset".

| Arm | Precision | Recall | Expected links that the local terms miss |
| --- | ---: | ---: | ---: |
| Local terms only | 11 of 12 (92%) | 11 of 32 (34%) | 0 |
| Direct links only | 22 of 22 (100%) | 22 of 32 (69%) | 14 |
| External terms only | 18 of 26 (69%) | 18 of 32 (56%) | 11 |
| **Local terms and direct links** | **25 of 26 (96%)** | **25 of 32 (78%)** | **14** |
| **Local and external terms** | **22 of 31 (71%)** | **22 of 32 (69%)** | **11** |
| All three | 28 of 37 (76%) | 28 of 32 (88%) | 17 |

- **An outside vocabulary fails the criterion again.** It finds 3 links fewer than direct links
  at the same budget, with 8 more wrong ones.
- **All three together find 3 more links** than local terms and direct links. They cost 8 more
  wrong ones and a second budget of rows.
- **Direct links have the limit of the first round.** An expected link and a direct link are the
  same kind of judgement by different readers.
- **The real text is harder to use.** 8 of 28 clauses have no expected link. The readers marked 9
  and 10 clauses as ambiguous, against 1 of 24 in the synthetic standard. Both readers called 6
  clauses organizational and 10 a mix.
- **Local terms reach less.** They find a third of the links here and three quarters in the
  synthetic standard.

**The effort in rows, written and accepted:** 11 and 10 local, 22 and 22 direct, 32 and 25
external. The time of a reviewer was not measured.

## Results: one rule for both arms on the synthetic standard

The first record said that the mapping reader's rule favoured direct links. The mapping reader
of this round judged all 90 proposals again with the common rule.

| Arm | Precision | Recall |
| --- | ---: | ---: |
| Local terms and direct links | 40 of 59 (68%) | 40 of 45 (89%) |
| Local and external terms | 39 of 69 (57%) | 39 of 45 (87%) |

**The gap in recall falls from 4 links to 1,** and the gap in precision stays at 11 points. The
mapping reader changed together with the rule, and the reader also judged the 92 external rows
of the pool again. So the test does not say how much of the change is the rule. The expected
links are those of the first readers. The recommendation of the first record does not change.

## Recommendation

1. **Store each link as a suggestion for review**, with the passage of the clause, the passage of
   the requirement, a reason, the known loss and the reviewer.
2. **Use "intersects" as the default relation.** Take "equal", "subset" or "superset" only from a
   person, and only for two named passages.
3. **Let no relation establish that a system meets anything.** A finding about a requirement can
   open a question about a clause. It cannot answer it.
4. **Keep cases N18 to N20 of the first record as negative tests** for any code that follows a
   link.

**The case against.** A person can give relations that are better than these. If the marking page
shows that a person agrees with a passage relation for most pairs, a passage relation can carry
more than a suggestion.

## What stays open

- **The score against a person's labels.** It waits for the marks, and so does the count of the
  unresolved pairs. The first results stay as they are.
- **A reason, a known loss and a review status on each row.** The request asks for them. The rows
  of this study have a relation, two passages and the relation of the passages only.
- **A person's labels.** The marking page holds the 29 pairs where the first round disagreed, 6
  other links that an arm missed, and 3 agreements. The page does not say which is which.
- **A company's own standard.** The real text is of a public body. A confidential standard needs
  the owner's permission and stays out of this repository.
- **The time of a reviewer.** No figure here measures it.

## Provenance

All work has the date 2026-12-30, at `4864bf5fb`. It used no paid model call.

| File | What it holds |
| --- | --- |
| `probe_mapping_relations.py` | The scores. `--check` compares a run with the stored results |
| `mapping-relations-data.json` | The instructions, the criteria, the hashes, the rows and the marks |
| `mapping-relations-results.json` | Each figure |

The data file holds no text of the Ministry of Justice and none of ASVS. A passage is a pair of
offsets, and each clause has its document and its SHA-256. The guidance is Crown copyright and
contains public sector information licensed under the Open Government Licence v3.0. Its source
is `ministryofjustice/security-guidance` at `61feff31c`.

These figures have no script: the choice of the 38 pairs, and the later readings of the three
"equal" rows.
