# Can a neutral graph replace the data flow diagram as the stored record? (#3159, second follow-up)

**Question.** Katra stores a system as a data flow diagram, the **System Model**, and an
assertion catalog. Could it store a graph that names no diagram, and compute the diagram as one
view of it, with no loss and with something gained?

**This file records evidence and a recommendation. It rules nothing.** It answers part 2 of the
[follow-up request](https://github.com/mstarks01/katra/issues/3159#issuecomment-8230296914). It
builds on #483, on the bottleneck record of #1003 and on experiments A, 28 to 34 and test 27 of
#2913. After those tests the maintainer
[dropped a stored graph as a goal](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050589790).

## Answer

**It can, and nothing measured here is a reason to do it. Extend the present registry instead,
one fact at a time, when a package reads the fact.**

| Stage | Result |
| --- | --- |
| **A. Same results from another record** | Holds on 1,244 inputs, where the record keeps the order of its items. The lanes read the same bytes |
| **B. Something gained** | Fails. The present record with 133 added lines decides 10 of 10 pairs. The neutral record gives the same 10 with the same rows, and none more |
| **C. Quality of extraction** | **Inconclusive.** It needs paid calls, and the budget is zero |
| **D. Quality of the assessment** | No paid call is necessary for the same record. A new way to extract stays **inconclusive** |

**The useful finding is in stage B.** Today's registry decides 1 of the 10 pairs. It holds 4 more
in words that no code reads, and it cannot hold 5. The missing facts are a purpose, a period, an
order of events, a duty and a limit.

**What the frozen rules say.** One part of stage A fails: with no position on its items, the
record gives other leads on 19 real models. Stage B fails too. Read strictly, only the rule
"retain" applies, and the stored record stays. "Extend selectively" is the author's
recommendation from the ten pairs, which show facts that the registry lacks.

## The neutral record

`neutral_record.py` is a prototype. No module of the service imports it.

- **Entities** have a type and a key. **Relationships** have a type, ends and a key, and can be
  the subject of a statement. **Statements** have a subject, a property and a scope, with one
  observation or more. **Processing** holds what code did, such as a repaired quote.
- An unknown, an absence, a conflict and a superseded answer are observations. Each observation
  keeps its origin, its basis and its evidence.
- The view computes the element types, the Element IDs, the trust zone of an element and the
  catalog.

**It is close to another spelling of today's two records.** The four entity types match the four
element types that are not a flow. Each attribute keeps its present name as a property. A fact
of the model and a row of the catalog about the same thing stay two statements. An assertion
that names another as its premise still holds that ID, and the ID holds an Element ID. This
departs from the frozen criterion. So stage A shows that the diagram can be
a view. It does not show that one neutral fact can replace the present pair.

**Each item is read.** In case 01, the view changes or fails without any one of the 16 entities
or 5 relationships, and without 104 of the 117 statements. The other 13 are empty notes.

## Stage A: the same results

Each input goes to the neutral record, to JSON text, and back through the view. The probe
compares the result with the present record.

| Input | Count | Source |
| --- | ---: | --- |
| Corpus models: 22 with no catalog, 18 of them again with their catalog | 40 | `evals/corpus` |
| Conflicts, scopes, answers and a correction | 21 | The fixtures of `tests/test_graph_api.py` |
| Parts that no input above holds: capabilities, each kind of processing, a superseded row, one scope in two orders | 3 | Written for this study |
| Catalogs from real outputs of the assertion pass, 911 rows | 64 | `evals/emissions`, with the model of the case |
| Models from real outputs of the extraction, with no catalog | 1,116 | `evals/emissions` |

| Check | Corpus | Stress | Rare parts | Real catalogs | Real models |
| --- | ---: | ---: | ---: | ---: | ---: |
| The model and the catalog are equal | 40 of 40 | 21 of 21 | 3 of 3 | 64 of 64 | 1,116 of 1,116 |
| Each answer of the graph API is equal | 40 of 40 | 21 of 21 | 3 of 3 | 64 of 64 | 1,116 of 1,116 |
| Each lane text has the same bytes | 40 of 40 | 21 of 21 | 3 of 3 | 64 of 64 | 1,116 of 1,116 |
| The questions are equal | 40 of 40 | 21 of 21 | 3 of 3 | 64 of 64 | 1,116 of 1,116 |
| The lane texts are equal after a shuffle of the lists | 40 of 40 | 21 of 21 | 3 of 3 | 64 of 64 | 1,116 of 1,116 |

The comparison covers 203,800 texts and 313 MB. The lane texts are those of STRIDE and of ASVS
at level 2.

**A loss that the first version had.** It gave two rows with the same qualifiers, in two orders,
one order. The gate accepts such rows, and the 61 first inputs hold none. An independent read
found the loss. The prototype now keeps the order, and the input is one of the 3 rare parts.

**A record with no order fails its criterion.** The record keeps a position on each item. Without
the positions, two things change:

- **A lead names another flow.** In 19 real models of case 13, several flows join the same two
  zones through an element that no source places. The rule of a **Through Path** takes the first
  flow in model order. So the lead names another flow of the same pair. The number of the leads
  stays the same.
- **A reason quotes another sentence.** In 4 corpus inputs and 10 real catalogs, the reason of an
  ASVS ruling cites another sentence that states the same fact. The ruling stays the same.

Each other lead, crossing, evidence entry and ruling is the same set. So the order of the
elements has a meaning today, and a neutral record must keep it. Both effects are in the
present code and follow its stated rules. This study does not call them defects and opens no
ticket.

**A partial record.** With no trust boundary, the view holds none and decides no crossing. The
record reports that no source states a boundary, and it names each element that no source
places. With no data flow, the view invents none.

**The cost.** The neutral record is 2.3 times the size of the present one as JSON on the
corpus, and 3.0 times on the real models. The prototype has 409 lines and moves no writer.
Test 27 of #2913 counted 43 modules that read the records directly. That count is older than
the typed graph API, which many readers use now.

## Stage B: what a richer record gains

**The test.** Ten pairs of cases. The two variants of a pair have one diagram, and a reviewer
reaches a different conclusion for each. Five pairs come from the request. Five come from a
held-out domain, a chemical reactor, that a separate sub-task wrote. The author froze the core of
the prototype and the first patch of the registry before a read of it.

**A form decides a pair** where code gives both conclusions from typed values. A value in
words does not count. Each rule says "open" where a fact is missing, unknown or disputed,
except where the pair is about the dispute (D5) or about the missing evidence (K5).

| Pair | The fact that differs | Today | Extended registry |
| --- | --- | --- | --- |
| K1 | The day on which a grant to a partner ends | In words | Decides |
| K2 | The purpose of a use of data | In words | Decides |
| K3 | How long data is kept | Not held | Decides |
| K4 | An approval before or after a refund | In words | Decides |
| K5 | A duty to review suppliers: does not apply, or no evidence | Not held | Decides |
| D1 | A trip active before or after feed starts | In words | Decides |
| D2 | A valve set at 9.5 bar or at 160 psi, with a limit of 10 bar | Not held | Decides |
| D3 | What a controller does when a signal stops | **Decides** | Decides, with today's predicate |
| D4 | A duty that a source does not mention, or says does not apply | Not held | Decides |
| D5 | Two records of a test that agree, or that contradict | Not held | Decides |

**The extended registry is real code.** The probe applies two patches to a copy of `src`. The
service's own validity gate accepts each row. The Evidence Catalog offers each row for a
citation. The graph reports the dispute of D5 with no new code. No pair needs a false process or a
false data flow.

**Claims and questions are tested less.** The schema of the base **Claim** accepts a claim that
names no element and cites the rows. No package, fan-in or critic read such a claim. Each new
predicate has the text of a question. No test shows that a job asks it, because the early
questions come from a list that does not name it.

| Patch | Lines | What it adds |
| --- | ---: | --- |
| For K1 to K5, frozen first | 106 | 3 subject types, 8 predicates, and 2 kinds of value: a date and a quantity |
| For the reactor | 27 | 3 predicates |

**The patch is a little more than new rows.** The two kinds of value add two patterns and two
branches in one function. The frozen criterion allowed only new rows. The author counts this as
small, and a reader can disagree.

**The neutral record adds nothing in this test.** With the same rows, its view passes the same
gate and gives the same ten conclusions. Without the rows of the registry it checks nothing: it
takes the date "2027-99-99 whenever" on an entity of the type "banana". So it needs the same
vocabulary, and the same work to write it.

**What the extension still owes.** Seven of 2,370 affected tests fail on the first patch, and
none on the present code. Six hold a count, a version, a digest or the links file to the
registry, so a real change must update them. The seventh is a rule: some package must read each
predicate. **So no row can enter before a package reads it** (ADR 0042). No prompt changes in the
patches, because no pass extracts the new predicates yet.

**A STRIDE finding still needs an element.** A **Threat** names one or more elements that it
affects. A finding about a duty needs a package whose claims do not. That holds for both records.

## Stages C and D

**Stage D, for the same record.** Where the conversion loses nothing, each lane gets the same
text, so the neutral record cannot change the expected quality. Single runs still differ, as they
do today. The probe compares the inputs of the lanes. It builds no request of the critic, whose
inputs come from the same model and the drafts. The six cases of #3148 are in the corpus set.

**Stage C is inconclusive.** The request asks first for the present extractor with both records.
Offline, the conversion of its saved outputs loses nothing, so the loss of normalization and of
projection is zero, and the extraction's own loss is what it was. No model call measured an
extraction that writes the graph directly. 1,165 of the 2,281 archived outputs fail today's gate
or carry an issue, and stage A does not cover them.
[`structured-knowledge-checks.md`](structured-knowledge-checks.md) corrects the reading of this
figure.

## Recommendation

1. **Keep the present record.** The typed graph API gives a consumer the neutral view already.
2. **Extend the registry with the first package that needs a fact.** Privacy (#170) is the
   likely one, and K2 and K3 show the rows: a purpose and a period.
3. **Use the two patches as a sketch and not as a change to merge.**
4. **Leave #3001 as it is.** It waits for a consumer that needs a fact about a relationship. K1
   has that shape, and a predicate with the scope of the grant was enough for it.

**The case against.** The patches put 3 subject types and 11 predicates in one closed table for
two small domains. Each step of the registry version makes stored catalogs unreadable. If
several domains arrive at once, the table can become the larger cost. That would be new evidence
for a neutral store. This study did not look for the two triggers that #2913 names.

## Limits

- The author wrote the prototype, the rows of each pair and the rules that decide them.
- In K5, D3 and D4 the stored value is close to the conclusion. Those pairs show that the record
  can hold the fact, and little about reasoning.
- **No pair tests what only a neutral graph offers,** such as a statement about a statement. So
  stage B can show that the extension is enough for these ten. It cannot show that it is always
  enough.
- A vessel and a valve have the type "artifact" in D2, as a data set does.
- The pairs are small and synthetic. They do not show that extraction can find such a fact.
- The request asks for error classes, margins, a cost ceiling and a rule to stop. The frozen
  criteria hold none, because no paid run took place. A later paid study must set them first.

## Provenance

All work has the date 2026-12-30, at `4864bf5fb`. It used no paid model call.

| File | What it holds |
| --- | --- |
| `neutral_record.py` | The prototype |
| `probe_neutral_record.py`, `neutral-record-results.json` | Stage A |
| `neutral_record_pairs.py`, `probe_neutral_record_pairs.py`, `neutral-record-pairs-results.json` | Stage B |
| `neutral-record-extension.diff`, `neutral-record-extension-heldout.diff` | The two patches of the registry |
| `neutral-record-heldout-domain.json` | The held-out domain |

Recompute and compare, offline:

```
KATRA_OFFLINE=1 uv run python docs/research/probe_neutral_record.py --check
KATRA_OFFLINE=1 uv run python docs/research/probe_neutral_record_pairs.py --check
```

The first takes about 2 minutes. `--archive` adds the real outputs and takes about 20.

**What changed after the freeze.** The criteria did not change. An independent read of the first
version led to the fix of the scope order, the 3 rare parts, the 64 real catalogs, the best rows
of today's registry, rules that keep a missing fact open, and the neutral record through the
gate. The second patch lost one predicate, because today's registry holds that fact.

| Frozen | SHA-256, first 16 characters |
| --- | --- |
| The criteria | `efecb9b3a0bf3961` |
| The prototype, before the fix | `d134a163170ffec1` |
| The first patch, with other file headers | `1769f086de70b549` |
| The held-out domain | `8c15e24963b249ef` |

These figures have no script: the 7 failed tests of 2,370, the 911 rows and the 1,165 outputs
that stage A leaves out. The count of modules is from #2913.

### The criteria, as frozen

- **written_before:** the neutral record, its fixtures and any comparison existed
- **stage_a:** The neutral record holds if, for each input, the record goes through its own JSON text and then gives (1) the same answers of each member of the graph API, (2) the same bytes of each text that a lane of STRIDE and of ASVS reads, and (3) the same questions. One unexplained difference fails it. The record may hold no System Model, no list of an element type and no Element ID as a stored field.
- **stage_a_order:** With the lists of the record in another order the result is the same. Where the record keeps no position, each set of leads, crossings, evidence and rulings is the same, and each difference is named.
- **stage_b:** The neutral record pays for itself if it tells apart at least one pair of cases, as typed values that code can read, that the present registry with a small extension cannot. A small extension is new rows of closed sets and no new kind of record.
- **stage_b_core:** The core of the neutral record is frozen by hash before the held-out domain is read.
- **stage_c_d:** No paid call. Identical lane inputs give a non-inferior quality with no paid run, because the model then reads the same bytes. Any claim about a new extraction is reported as not measured.
- **decision:** Retain, if stage A or stage B fails. Extend selectively, if stage A holds and an extension covers the pairs. Advance to a migration review, only if stage A and stage B hold.
