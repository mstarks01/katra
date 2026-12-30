# Where does structured knowledge limit the discovery of threats? (#3159, third follow-up)

**Question.** The [third request](https://github.com/mstarks01/katra/issues/3159#issuecomment-8232857509)
asks for three offline checks of the earlier results. It also asks for one bounded study of how
an agent finds a threat: from a weak extraction, from a weak procedure, and with other access to
the evidence.

**This file records evidence and a recommendation. It rules nothing.** No model was called. So
it says what a lane is given and what the service accepts. It does not say what a model finds.

## Answer

**No test here shows that the stored structure limits the discovery of threats. The offline tests
find limits. For a missing element and for a weak procedure, the service accepts a finding on a
nearby element today. Whether a model writes such a finding is not measured.**

| Part | Result |
| --- | --- |
| **1. The 1,165 outputs left out** | 800 lacked only their own input in the first replay. A rule or a closed set of today refuses 229 more. The gate of their own day refused 136. The 800 and the 229 all hold in the neutral record |
| **2. The order of parallel flows** | A flow with a missing control keeps its own lead in each order. A protected flow with personal data loses its only STRIDE lead in half of the orders. None of the 1,116 models tested shows this |
| **3. Two grants of the same access** | A name for the grant is enough for the questions asked, and no consumer exists. Do not activate #3001 now |
| **4. A weak extraction** | The prompt already asks a lane to report a missing element against the nearest real one, and the service keeps such a finding. How often a lane does so is **inconclusive** |
| **5. A weak procedure** | A true finding passes when it names an element and quotes the procedure. Discovery by a model is **inconclusive** |
| **6. Access to the evidence** | Retrieval of the Sources adds no text that a lane lacks today. All comparisons of quality are **inconclusive** |

**Recommendation.** Keep the stored record, and do not pay for a study now. The end-to-end sweeps of
[#3163](https://github.com/mstarks01/katra/issues/3163) will show which findings a weak extraction
loses. With a manual read, they also show which ones the lanes still find. Decide on the study after
that.

## A correction of the earlier record

[neutral-record.md](neutral-record.md) says that 1,165 archived outputs fail today's gate or carry
an issue. **That is true only of the first replay, which gave each output the text description of
its case.** Some sweeps read a diagram in place of the description. Their citations name
the diagram, which the first replay did not have, so the gate reported `invalid-reference` for each
one. Of the 1,165, 800 pass today's gate with their own input.

The conclusion of that record stays. The replay now covers 2,145 archived outputs, not 1,116.

## Check 1: the outputs left out

Each output has one primary reason. A test for a reason runs in the order of the table.

| Primary reason | Outputs |
| --- | ---: |
| The first replay gave it another input. It passes with its own | 800 |
| The gate of its own day refused it, and today's gate refuses it | 136 |
| The gate of its own day accepted it, and a rule or a closed set of today refuses it | 229 |
| **Left out by the first replay** | **1,165** |
| Accepted by the first replay | 1,116 |
| **Total** | **2,281** |

**The categories of the request:**

- **An old version.** The 229 outputs are not extraction failures. Their codes today are
  `diagram-node-missing` (139), `illegal-asset-tag` (86) and `diagram-edge-missing` (4).
- **Malformed or incomplete.** Each refused output still holds a parsed model. On their own day,
  the 136 outputs failed most often on `unverifiable-excerpt` (54), `invalid-reference` (43),
  `assumption-on-unknown` (14) and `diagram-node-missing` (12). The other 13 have
  `duplicate-id` or more than one code.
- **Conflicting evidence.** No code of the gate means this, so the archive cannot show it.
- **Accepted with issues.** The gate has no level for a warning. But 51 of the 1,116 accepted
  outputs were refused on their own day: 45 for `unverifiable-excerpt` and 6 for
  `invalid-reference`.

**By input.** The share refused differs by the input that the sweep read.

| Input of the sweep | Outputs | Pass today | Only today refuses | Refused then and now |
| --- | ---: | ---: | ---: | ---: |
| Description | 1,286 | 1,116 | 86 | 84 |
| Drawn diagram | 609 | 423 | 143 | 43 |
| Exported diagram | 258 | 249 | 0 | 9 |
| Architecture diagram | 128 | 128 | 0 | 0 |

**By size.** The difference is small. In the sweeps of a drawn diagram, the median is 21 elements for
the refused outputs and 16 for the accepted ones. But the cases differ between the two groups.
Inside one case, the medians differ by at most 2 elements, and they are equal in 8 of 15 cases. In
the sweeps of a description, the refused median is larger in 9 of 16 cases, equal in 5 and smaller
in 2. The differences go from 3 fewer to 2 more elements.

**By case and by schema.** The results file holds the table by case, the table by sweep, and all
codes of each refused output. An output does not store its schema version, so the sweep stands
for it.

**The replay.** The request asks for a sample of the recovered outputs. The probe replays all 800,
and also the 229 that only today refuses. The adapter gives each output the Sources of its own
sweep for the gate, and changes no value that a model wrote. The replay itself reads only the model.
It compares 150,360 lane texts.

| Check | The 800 that pass with their own input | The 229 that only today refuses |
| --- | ---: | ---: |
| The model and the catalog are equal | 800 | 229 |
| Each answer of the graph API is equal | 800 | 229 |
| Each lane text has the same bytes | 800 | 229 |
| The questions are equal | 800 | 229 |
| The lane texts are equal after a shuffle of the lists | 800 | 229 |

With no positions in the record, 5 of the 229 give another STRIDE lead. This is the effect of order
that the earlier record describes, and check 2 tests it.

**Not resolved.** The probe did not replay the 136 outputs that their own day refused. Some of them
hold a reference to an element that does not exist, so the service cannot compute their crossings.

## Check 2: the order of parallel flows

**Where the question comes from.** A **Through Path** lead covers an element that no source places
in a zone. For each pair of zones, the lead names the first flow in and the first flow out, in
model order. In 19 archived models of case 13, a pair of zones has a choice of flows.

**The fixture.** One gateway is in no trust boundary. Two flows come in from one zone, and two go
out to another. In the control, parallel flows state the same facts. In each variant, one fact of
one flow differs. The probe reads all 24 orders.

| The fact that differs, on a flow in or a flow out | Orders in which no STRIDE lead names the flow | Its own STRIDE lead |
| --- | ---: | --- |
| None (control) | 12 of 24 | None |
| Authentication absent, or unknown | 0 of 24 | Spoofing |
| Encryption absent | 0 of 24 | Tampering |
| Encryption absent in one environment | 0 of 24 | Tampering |
| Personal data on a protected flow | **12 of 24** | None |

**What stays the same in all 24 orders:** each lead of another rule, the set of evidence rows, and
each lane text except four, as a set of lines. The four are the STRIDE candidate lists of spoofing,
tampering, repudiation and information disclosure. An ASVS lead names the flow in each order. The
crossings and the model also show each flow, but that holds for any flow, so it proves little.

**What this means.** An unsafe flow keeps its own lead. By the frozen criterion, the order changes a
citation and not an exposure.

**That criterion is weak,** because it accepts the crossing as enough. By the leads alone there is a
gap: a protected flow with personal data has no STRIDE lead in half of the orders, and no evidence
row in any order. No test here shows whether a model then misses a threat.

**The smallest case** has three flows. No STRIDE lead names the flow in 3 of its 6 orders. The
probe builds this case, so it is the stored fixture.

**Group the flows, or list each one:**

| Rule | Leads in the smallest case | Orders with a hidden flow | Paths in the 1,116 archived models |
| --- | ---: | ---: | ---: |
| Today: the first flow of a pair of zones | 4 | 3 of 6 | 142 |
| One for each different set of facts | 8 | 0 of 6 | 156 |
| One for each flow | 8 | 0 of 6 | 161 |

Of the 19 models with a choice of flows, 14 have flows that state different facts. All 19 are
runs of one case. **In none of the 14 does a flow lack a STRIDE lead,** so the gap does not occur in
these models.

If a later change touches this rule, use one path for each different set of facts. That
adds 14 paths to these models. The probe compares four facts: the state of the authentication, the
state of the encryption, the operations and the assets. A difference in another fact stays hidden.

## Check 3: two grants of the same access

**The fixture.** Two grants give one principal the same operation on the same resource. They differ
in limit, period, approver and revocation. The questions ask whether an amount is permitted on a
day, and by whom. The validity gate, the answer writer and the graph are the service's own, on a
copy of `src` with new predicates.

| Form | Plain | A Source contradicts | A revocation names no grant | After a correction |
| --- | ---: | ---: | ---: | ---: |
| Today's registry, in words | 0 of 8 | 1 of 4 | 2 of 4 | Not run |
| Scope qualifiers with the name of the grant | 8 of 8 | 4 of 4 | 4 of 4 | 8 of 8 |
| The relationship ID of ADR 0181, with the name | 8 of 8 | 4 of 4 | 4 of 4 | 8 of 8 |
| A grant with an ID of its own | 8 of 8 | 4 of 4 | 4 of 4 | 8 of 8 |
| Scope qualifiers, no name | 4 of 8 | 2 of 4 | 0 of 4 | 3 of 8 |
| The relationship ID, no name | 4 of 8 | 2 of 4 | 2 of 4 | 3 of 8 |

- **Today's registry never gives a false "yes".** This follows from the test: no code reads the
  words of a grant, so each answer is "unknown".
- **With a name, the three forms are equal.** This also follows from the test. Each form gives the
  same facts, with the name as the key, to the same rule. The name in a qualifier is already an
  address for the grant.
- **With no name, the two grants merge.** After a correction, one answer names the wrong approver
  in each of the two forms. The gate reports `duplicate-assertion` for the relationship.
- **A second name is the open risk.** Another Source calls one grant by another name. Each form then
  gives 3 right answers of 8 and 3 false "yes". A guard changes the false "yes" to "unknown", and the
  right answers stay at 3. No form knows that the two names mean one grant.

**The code.** The scope form needs 15 lines, the grant 17 and the relationship 38. Each one also
needs the shared rule, which has 50. These counts leave out the subject types, the ID pattern and
the extra predicate that the last two forms need, so they flatter those forms. The new predicates
break 7 tests that hold the present closed sets, and 1,511 tests pass.

**Do not activate #3001 now.** The reason is that no consumer exists. The test shows that a name was
enough for these questions. **It does not test the second part of #3001,** which records the element
that a mention names. Neither part decides when two names mean one grant. If a package needs facts
about a grant, add the scoped predicates and require the name. Then decide who says that two names
mean one grant.

**One expected answer changed after the first run.** The key said that an unnamed revocation makes
an amount of 400 unknown, but both grants permit it. A question on another day replaced it. All
forms were scored again on the new key.

## Question 4: a weak extraction

**What a lane reads.** The prompt of each lane holds the full text of the Sources. Over 21
development cases, the Sources have 38,557 characters, and the System Model part has 268,432.

The prompt says that the model decides the topology, and that the lane invents no element. **It also
tells the lane what to do when something material seems missing: say so against the nearest real
element.**

**What each fault removes.** The probe makes one change at each target of each of 128 must-finds. The
table counts changes, not must-finds.

| Fault | A lead stays | A lead appears | The lead is gone | No lead before or after | No element of the reference stays | Change not possible |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A component or a flow is missing | 88 | 0 | 54 | 25 | **84** | 0 |
| A boundary is misplaced | 159 | 5 | 12 | 26 | 0 | 49 |
| Two elements are read as one | 44 | 0 | 17 | 10 | 72 | 108 |
| A stated control reads "unknown" | 34 | 6 | 0 | 2 | 0 | 208, and the gate refuses 1 |

- **The 84 are a worst case, not a loss rate.** A reference often names a component and its flow, and
  the change removes both. In all 84, an element that a flow joins to the lost one stays, so a finding
  still has an element to name. The same holds for the 72 merged elements.
- **The rate in a real extraction is not known on this basis.** The nearest figure is from
  QA-2026-10-15-02: five sweeps of one model over 16 cases, for STRIDE and ASVS together. About 16 of
  191 must-find claims a sweep touched a lost element. It was about 25 before a prompt change. That
  figure counts a claim that loses one element, and the 84 count a claim that loses all of them.
- **The words stay.** 379 of 380 element quotes are in a Source. The reviewed models cite these
  Sources, so this is a condition of the test and not a result.

**What the service does with a finding about a missing store.** The probe wrote each finding and ran
the service's own resolver and fan-in on case 01.

| The finding | Fate |
| --- | --- |
| It names the nearest process and quotes the Source | **Kept** |
| It names the nearest process, with the store in `absent_elements` | **Kept** |
| It names both and quotes the Source | Kept, and it loses the store |
| It names the store only | Dropped: `absent-elements` |
| It names the nearest process and rewords the Source | Dropped: `unverified-grounds` |
| It names no element, or a trust boundary | Refused by the schema |

So the route that the prompt asks for works. **Its weakness is that the missing element stays in
prose.** Code does not count it, and does not send it back to the System Model.

**What saved runs show.** 212 different STRIDE analyses are on the author's machine, and most of them
start from the reviewed model. They lost 2 claims for an empty element list. One end-to-end run of
case 16 has an analysis run beside it, but the reference changed between the two. So the saved runs
do not measure recovery.

**Not tested:** an omitted exception to a recovery procedure, a dropped restriction in a procedure,
and a relationship that the registry does not know. Recovery, a false recovery, and a failure to read
against a failure to reason need a model.

## Question 5: a weak procedure

**The pairs.** Six synthetic pairs cover an account recovery, an emergency deployment and four other
procedures. The system document is the same in all variants of a pair. One sentence of a handbook
makes the procedure weak, safe or not stated. The benign variant is the safe one with an
irrelevant second sentence.

| The finding, as the probe wrote it | Weak | Safe | Benign | Not stated |
| --- | --- | --- | --- | --- |
| It names an element and quotes the weak sentence | Reaches the critic, 6 of 6 | Dropped, 6 of 6 | Dropped, 6 of 6 | Dropped, 6 of 6 |
| It names an element and quotes the sentence that is there | As above | Reaches the critic, 6 of 6 | Reaches the critic, 6 of 6 | Reaches the critic, 6 of 6 |
| It names no element | Refused by the schema, 6 of 6 | | | |
| It names a subject for the procedure | Dropped, 6 of 6 | | | |

**Three points follow:**

1. **The request asks whether a sound finding is lost for lack of an element.** The schema refuses a
   STRIDE finding that names no element. That is its rule, and the probe only confirms it. In each of
   the six pairs, an element was available: the one that the procedure protects.
2. **A quote check stops a finding that rests only on an invented quote.** It does not stop one that
   also has a true quote on another point.
3. **Only the critic can stop a wrong reading of a true sentence.** Code cannot tell a safe
   procedure from a weak one.

The expected findings quote only the handbook. So the probe does not test evidence that is split
across documents, and it does not score the consequence, the prerequisites or the uncertainty.

**Where a loss can occur:**

| Stage | Offline result |
| --- | --- |
| Extraction | Not measured. The System Model has no place for a procedure |
| Lane input | No loss. The lane reads the full text |
| Draft by the lane | Not measured |
| Claim validation | Lost with no element, kept with one |
| Critic and final report | Not measured |

## Question 6: access to the evidence

**Added retrieval has nothing to add today.** Each lane already reads each Source in full. So arm D,
as an addition to arm A, gives no new text, and the two collapse. Arm D in place of the full Sources
is another arm. It gives a lane less text, and it has a meaning where the Sources do not fit in a
prompt. The corpus has no such case, and this record does not test it.

| Arm | What the lane gets | State |
| --- | --- | --- |
| **A** | Today: the model, the leads and the full Sources | The baseline. #3163 measures it with natural extraction errors |
| **P** | Arm A, with a typed field for a missing element in place of prose | Only if the lanes lose findings to missing elements |
| **B** | The model and its evidence, with no Sources | After A |
| **C** | The Sources and a list of the elements, with no other structure | After A |
| **D** | Selected parts of the Sources in place of all of them | Only for Sources that do not fit |
| **E** | Two separate paths, joined | Only if B and C find different threats |

## The study, designed and not run

**Step 1 costs nothing more than the sweeps already planned.** Stage 2 of the runbook in
[#3163](https://github.com/mstarks01/katra/issues/3163) runs the lanes on the reviewed models. Stage 3
runs the same models end to end, five times over the corpus. The maintainer compares the two:

```sh
uv run python -m evals.harness.run extraction-losses <stage 3 run> <stage 2 run>
```

This gives each reference one of four fates: found in both runs, lost in both, lost only end to end,
or found only end to end. For each finding lost only end to end, it names a missing element or a
different attribute, or it says that the model held both.

**It does not count a recovery.** Four points need care:

- The tool gives the name `recovered` to a finding that only the end-to-end run has. That is noise, or
  a better reading of the Source.
- A lane that finds a threat in spite of a missing element has the fate `both`. To find these, join the
  missing elements of each case with the elements of each must-find that has this fate.
- A finding that the lane put on another element can count as lost. So a person reads each loss with
  a missing element.
- Each comparison is one pair of runs, with the noise of both. Compare the five pairs. Use the STRIDE
  runs of the winning step, and leave out case 21. Check that both runs have the same thinking level
  on the base tier.

**Step 2 is a paid test of one arm against A, and only on evidence from step 1.** If the lanes seldom
lose a finding to a missing element, stop. If they often do, test arm P first.

| Calls of the lanes | Count | At the mean price | At the highest price |
| --- | --- | ---: | ---: |
| A against P: 4 cases, 4 graphs, 2 arms, 2 lanes, 3 repeats | 192 | $10.08 | $13.31 |
| No harm to tampering in transit (#3148): cases 06, 08, 12, 13, 2 arms, 3 repeats | 24 | $1.26 | $1.66 |

**These prices are not a budget.** They are for the lanes only. The mean, $0.0525 for each call, is
from the 60 calls of QA-2026-12-30-04-E1. The highest, $0.0693, is the dearest call of that audit.
They leave out the critic and each repeated request. Another vendor has another price. A test of
question 5 end to end has no price, because no end-to-end run of the present code gives one.

**Freeze before the first paid call:**

- **Cases.** Another author writes the holdout cases, with the expected threats, the non-threats and
  the prerequisites. Case 21 stays sealed. The four graphs are: intact, one component missing, two
  components merged, and one component missing with its words removed from the Sources. In the last
  one, a correct lane says nothing about the component.
- **Settings, spend cap and number of runs.** Compute the number of runs from the base rate of step 1.
- **The same final rules.** Each arm uses the same quote check, fan-in, critic and publication rules.
- **Scores.** A reviewer who does not see the arm scores must-find recall by meaning, validated
  threats, unsupported confirmations, missed prerequisites and correct silence. A finding of arm P
  about a missing element gets a score of its own. The critic cannot confirm it before the element is
  in the model. Code counts refusals, latency and dollars. Count a paraphrase once.
- **Unexpected findings.** A second reviewer reads each one before it counts.
- **Kinds of failure.** Keep these apart: the text lacked the fact, the lane did not cite it, the lane
  reasoned wrongly, and the service refused the finding.

**Stop rules.** Stop if arm P recovers less than 25% of the must-finds that a missing element costs. Stop
if it adds 10% or more unsupported claims. Stop if it loses a tampering must-find that arm A finds in
each repeat.

## Decisions for the maintainer

| Decision | Recommendation |
| --- | --- |
| Pay for a study of threat discovery | No, not now. Read the Vertex sweeps of #3163 first |
| Activate #3001 | No, not now. No package reads a fact about a grant, such as its limit or its period. When one does, require a name for each grant |
| Change the Through Path rule | Not now. Use one path for each different set of facts when the rule next changes |

## Limits

- One author wrote the fixtures, the expected answers and the pairs. No person reviewed them.
- A finding that the probe writes shows what the service accepts. It does not show that a lane
  writes it.
- The faults change one thing at a time in a reviewed model. A real extraction fails in several
  places.
- The order test uses one topology, and the real models with a choice of flows are all from one case.
- The archive holds many runs of few cases, so its counts are not rates for new systems.
- Case 21 is the one holdout case. The counts of the archive include it, and no fixture, rule or
  threshold here uses its content. Cases 14 and 15 are spent holdouts, and question 4 reads them as
  development cases.

## Reproduce it

Each probe makes no model call and has `--check`, which compares a new run with the stored results.

```sh
export KATRA_OFFLINE=1
uv run python docs/research/probe_excluded_outputs.py --replay --check      # about 20 minutes
uv run python docs/research/probe_parallel_flow_order.py --archive --check  # some minutes
uv run python docs/research/probe_grants.py --check
uv run python docs/research/probe_degraded_graphs.py --check
uv run python docs/research/probe_procedural_pairs.py --check
```

The base revision is `4ffaf6bb6`. The first probe needs a clone with the full history.

These figures have no script here: the 7 failed and 1,511 passed tests, the counts of saved runs,
and the statement that most of them start from the reviewed model. The saved runs are local reports
that the repository does not hold.

### The criteria, as frozen

The SHA-256 of the file starts with `a15b74407ae55000`.

- **written_before:** the recovery of an excluded output, any permutation of a Through Path fixture, and any grant fixture. The issue codes of the 1,165 outputs were already counted, and the author had seen that the diagram sweeps lack their source.
- **check_1:** Each of the 2,281 outputs has one primary reason. The order of the reasons is: another input than the sweep read; refused on the day of the sweep; accepted on the day and refused today; accepted today. The sum is 2,281. An adapter is lossless where it changes no value that the model wrote: a source given back, or an ID in its present form. A recovered output goes through the replay of the neutral record with no difference, or the difference is reported. Complexity and issue rates compare only sweeps of one input set.
- **check_2:** With equivalent parallel flows, a permutation may change the flow that a lead names and nothing else. With one security-relevant fact that differs, the check fails if some order hides the exposed flow from each lead and each crossing that a lane reads. A different flow in a Through Path lead, where the exposed flow still reaches the lane through its own lead, its crossing or its row in the evidence, is a change of the citation and not of the exposure.
- **check_3:** A form passes a question where code gives the right authority at each time from typed values, moves no approval from one grant to the other, says that the authority is unknown where the evidence is ambiguous, and gives the same answer after a correction and a replay. #3001 is recommended only if the addressable grant passes a question that the minimal extension of the registry cannot pass, and a named consumer needs the question.
- **study:** No paid call and no stand-in for a lane. Saved outputs answer what they can. A comparison that needs a fresh call gets a frozen design and a price, and no result.
