# How frameworks relate, and whether the System Model must grow (#2913)

**Question.** Four parts, from the maintainer's direction for this record:

1. How do two **Framework**s relate in this service today?
2. Must the **System Model** grow before more frameworks and an attack path can use it?
3. Which published standard fits which kind of link between frameworks?
4. What happens when one job offers most of the popular threat frameworks?

The maintainer's words set the direction:

> I would like a way to describe relationships across arbitrary standards and threat
> models, hopefully using an industry standard. Or perhaps it is more useful to have one
> standard for threats and another for standards, with a crosswalk layer.

> I prefer industry standards where possible, and I would like to find attack paths across
> multiple frameworks in the future. I don't think the current stride-based system model
> will be sufficient as more frameworks are added.

> I expect to add arbitrary corporate standards as well as LINDDUN. But as a security
> product, I would also consider MITRE standards that reveal attack paths or TTPs.

**This file records evidence, options and a recommendation. It rules nothing.** Each
recommendation below is the author's, and each is marked. The open decisions are in Part 10.

This record follows [`system-model-evolution.md`](system-model-evolution.md) (#483). It
does not replace that record. Part 1 says which of its findings still hold.

**Method.** Five kinds of evidence, kept apart.

1. **The repository, at `7cf2bf8`.** `probe_framework_model.py` computes each repository
   number.
2. **Public crosswalk data, read on 2026-12-24.** The OpenCRE API, and the file
   `mapping_v4.0.3_to_v5.0.0.yml` of the OWASP ASVS repository.
   `probe_framework_crosswalk.py` computes each crosswalk number.
3. **MITRE D3FEND, releases 1.0.0 to 1.6.0.** `probe_framework_d3fend.py` computes each
   D3FEND number.
4. **One paid test of a model, 7 calls, $0.156 at list price.**
   `probe_framework_classification.py` reads its recorded answers. Part 5 describes it.
5. **NIST SP 800-53 in OSCAL, and the CTID map from ATT&CK to 800-53.**
   `probe_framework_controls.py` computes each 800-53 number. One part of it reads a
   local sweep that git does not track, and Part 9 says so.

**A caution that applies to each number.** No person signed a measurement in this file.
The author chose the CAPEC patterns, the CWE entries, the D3FEND classes, the 12 kinds,
the ATT&CK techniques, the two tables, the fit rule, and the expected links and controls
of case 01. Each section says where a number depends on such a
choice. A marking sheet of 80 pairs for cases 14, 21 and 08 exists outside the
repository, and no person marked it. This file reports nothing from it.

---

## TOP-LINE RECOMMENDATION

**Recommendation: keep the five element types as the base of the System Model. Add a
central table of kinds for the things the assertion layer already names. Keep each published
standard outside the model, as reference data that a table points to. For a job with many
frameworks, keep a full package only where a framework needs its own judgement.**

Eight findings support it.

1. **Frameworks meet at the Element ID and nowhere else.** That is a stated design, and
   the code holds it. An attack path needs more: what the attacker holds after a step.
   No field holds that today.
2. **The System Model already grew, in the assertion layer.** The registry holds 55
   predicates. 12 of them admit a subject that is not an element. The corpus holds 55
   such facts. But 35 of those 55 name their subject in words, and all 24
   `authorization-grant` rows name their resource in words. Code cannot follow a word.
3. **Each design-time peer keeps the same core.** LINDDUN PRO, pytm, Threagile and the
   Open Threat Model all use processes, data stores, external entities and data flows.
   The last three also have a boundary or a zone. The five types are not the limit. The missing parts are identity, credential and data as
   things that a link can point to.
4. **A short list of kinds is stable where a large ontology is not.** One model gave the
   same answer in three runs for 76 of 78 corpus terms with 12 kinds, and for 58 of 78
   with the 903 D3FEND classes. This measures agreement, not correctness.
5. **For threat to requirement, CWE with OpenCRE's manual links did better than CAPEC.**
   On case 01 the CWE chain found 12 of 15 expected links and the CAPEC chain found 4.
   The comparison favours CWE, because the author chose the CWE entries with the
   expected links in view.
6. **D3FEND does not link a design weakness to a design requirement.** 28 of its 943 CWE
   classes have a relation to an artifact, and none of the 19 CWE entries of case 01 is
   among them. Its defensive techniques are mostly operational.
7. **Cost and repeated findings grow with each framework.** Five popular frameworks give
   55 lanes against 23 today, and five critics. One weakness can then appear four or
   five times, with a separate **Verdict** each time.

8. **A table from a ground to an 800-53 control gives most findings a control, and not
   always the right one.** On a local sweep, 366 of 374 STRIDE findings get a control,
   and 277 get one that fits the category by the author's rule. Repudiation and denial
   of service fit least. Neither the table nor the rule is signed.

**What this does not recommend.** D3FEND, or any ontology, as the internal model. A
merge of the findings of two frameworks. A shared identifier inside **Claim** identity.
A node for a policy, a member of staff or a supplier.

---

## PART 1 — How frameworks relate today

### 1.1 The diagram

**Five element types**, in `katra.system_model`: **External Entity**, **Process**,
**Data Store**, **Data Flow** and **Trust Boundary**.

**Three links by ID.** A data flow names its `source` and its `destination`. An external
entity, a process and a data store each name one trust boundary in `trust_zone`. Trust
boundaries are flat.

**The attributes this service adds to the classic diagram.**

| Kind | Fields |
| --- | --- |
| Closed enum | `exposure`, `interface_kind`, `operations`, `kind` on an external entity, `kind` on a trust boundary |
| State and text | `authentication`, `encryption_in_transit`, `encryption_at_rest`. Each holds a `state` (`stated`, `absent`, `unknown`) and a `detail` |
| Text | `technology`, `protocol`, `data_description`, `data_classification`, `description`, `notes` |
| Tags | Six **Asset** tags. An asset is a tag on an element and not a type |

The #483 record recommended a state beside each control string. The code now holds that
state. Its finding that `technology` is free text still holds.

### 1.2 The assertion layer

`katra.assertions.REGISTRY` holds 55 **Predicate**s. The assertion pass extracts 27 of
them.

| Measure | Count |
| --- | ---: |
| Predicates with a `term` value | 44 |
| Predicates with a `text` value | 6 |
| Predicates with a `reference` value | 5 |
| Predicates that copy into a field of an element | 7, into 6 fields |
| Predicates that admit a subject of type `principal`, `credential` or `artifact` | 12 |

A **Subject** has six types. `component`, `interaction` and `zone` are the graph's, and
the ID of such a subject is an Element ID.
`principal`, `credential` and `artifact` exist in the assertion layer only. A subject of type
`principal` is an actor of the analysed system, not a **Principal** of this service.

**The five reference predicates are the typed relations that exist today.**

| Predicate | From | To |
| --- | --- | --- |
| `network-membership` | component | zone |
| `credential-presented` | interaction or principal | credential |
| `administrative-authority` | principal | component |
| `represented-by` | principal | component |
| `tenant-ownership` | component or zone | principal |

`authorization-grant` is not among them. It has a text value, and it names its resource
and its operation as text qualifiers.

**The corpus shows how much of this extraction can use.** 18 of the 22 cases hold a
`facts.json` file, with 368 facts in total.

| Measure | Count |
| --- | ---: |
| Facts whose subject is not an element | 55 (principal 32, credential 22, artifact 1) |
| Of those, the subject is a typed ID | 20 |
| Of those, the subject is words | 35 |
| `authorization-grant` rows | 24 |
| `authorization-grant` rows whose resource is an Element ID | 0 |
| `network-membership` rows | 136 |
| `credential-presented` rows | 7 |
| `tenant-ownership` rows | 6 |
| `administrative-authority` rows and `represented-by` rows | 0 |

Read the table as the state of the base. The corpus knows who holds a right. It does not
say, in a form that code can follow, which element the right is on. Two of the five
relations have no corpus row at all.

### 1.3 Capabilities

`katra.capabilities.CAPABILITIES` holds 166 keys. A package reads them only where its
record declares `capability_keys`. The ASVS record declares 163 of the 166, and the
STRIDE record declares none. The capability reader runs only where a selected package
reads a **Capability** (`reads_capabilities`, ADR 0086).

### 1.4 What a package reads from the assertion layer

48 predicates copy into no field. Each **Framework Package** gives each of them a read
class (`predicate_classes`, ADR 0182), and names the **Candidate** rule that reads it,
where one does (`predicate_readers`, ADR 0042).

| Package | Predicates that a rule reads, of 48 |
| --- | ---: |
| STRIDE | 10 |
| ASVS | 0 |

Each lane still receives the settled facts as evidence rows.

### 1.5 Where two frameworks meet

The glossary states the design: frameworks do not see each other. The code agrees.

- **The System Model and the evidence.** Each selected framework reads the one **Valid
  System Model** and the one **Evidence Catalog**.
- **The Element ID.** `Report` holds one block for each framework. Its docstring says
  that nothing merges the blocks, and that a reader joins them on the Element ID with no
  model call.
- **The bands.** Each package declares its bands, the highest first. The highest band of
  each package ranks equal in a job that selects two.
- **The units of a Control.** Each package declares the units that a **Control** row may
  name (ADR 0123).

**Three things are specific to one framework.** The 21 verbs of `katra.actions` are
required on a STRIDE **Threat** and optional on the neutral **Claim**. The **Attacker
Position**, with five values, exists on a STRIDE threat only. Each framework has its own
**Critic**.

**One gap matters for an attack path.** A STRIDE threat states where the attacker stands
before the action. No field states what the attacker holds after it. A path needs the
second fact to connect one step to the next.

### 1.6 What changed since #483

The #483 record rejected a node type for an identity and any ontology. It applied two
tests: extraction can recover the thing from prose, and a consumer reads it. Two facts
are different now.

1. **The assertion layer (#926) extracts principals and credentials.** 12 of the 27
   extracted predicates admit a subject outside the graph, and the corpus holds 55 such
   facts.
2. **An attack path would be a consumer.** The maintainer names it as a goal. No code
   reads a path today.

The first test is partly met and the second is a stated intention. Neither is a
measurement of extraction quality on a new kind.

---

## PART 2 — What peer models hold

Read on each project's page or source on 2026-12-24. The Threagile schema and the
coreLang source were read as files. The others were read as pages.

| Project | What it models |
| --- | --- |
| LINDDUN PRO | A DFD: processes, data stores, external entities and data flows. Its page does not name trust boundaries |
| OWASP pytm | Its README lists Server, ExternalEntity, Datastore, Actor, Process, Dataflow, Boundary, Lambda, LLM and Agent. Data is an object of its own |
| Threagile | A technical asset is one of `external-entity`, `process`, `datastore`. Beside them: data assets, 7 types of trust boundary, shared runtimes and 56 technologies |
| Open Threat Model | Components, trust zones, data flows and assets, with a parent object for nesting. It also holds threats and mitigations |
| coreLang (Apache-2.0) | 19 asset types, among them Application, Credentials, Data, Identity, Group, Privileges, Network, ConnectionRule, User and SoftwareVulnerability |
| CycloneDX 1.7 | 13 values of component `type`, as the #483 record lists them |
| MITRE ATT&CK | No system diagram. Tactics and techniques as STIX 2.1 objects with typed relationships |

**Two readings.**

- Each design-time tool keeps the DFD core. pytm, Threagile and the Open Threat Model
  add data as a thing of its own. LINDDUN PRO does not.
- coreLang is the one peer built to compute an attack path. It alone lists an identity,
  a credential and a privilege as types, beside data. That matches the gap of 1.2.

---

## PART 3 — A crosswalk from a threat to a requirement, on case 01

**The question.** Can a public crosswalk say which **ASVS Requirement** answers a STRIDE
threat, with no model call?

**The expected links.** Case 01 holds 19 reference threats and 19 ASVS reference
records, so 361 pairs. Before the runs, the author wrote the pairs that concern one
weakness: 15 links, on 13 of the 19 threats. `framework-relationships-case-01-links.json`
holds them. They are unsigned.

**Two chains.** Each goes from an OpenCRE topic to ASVS 4.0.3, and then to ASVS 5.0.0
through the OWASP mapping file.

- **CAPEC.** The 21 verbs map to CAPEC patterns, chosen by the name of the pattern.
- **CWE.** Each threat maps to one or two CWE entries. The author chose them with the
  expected links in view.

**What OpenCRE holds.**

| Measure | Count |
| --- | ---: |
| ASVS records, all of release 4.0.3 | 277 |
| Of those, with a 5.0.0 requirement in the mapping file | 228 |
| CAPEC links, all of type "Automatically linked to" | 1,799 |
| CWE links of type "Linked To" | 247 |
| CWE links of type "Automatically linked to" | 2,711 |

OpenCRE holds no ASVS 5.0.0 record. 49 of its 277 ASVS entries have no 5.0.0 target, so
each chain loses them.

**The results.**

| Chain | Links given | Correct | Expected links found, of 15 |
| --- | ---: | ---: | ---: |
| Same element alone | 123 | 13 | 13 |
| CAPEC | 27 | 4 | 4 |
| CAPEC and same element | 12 | 4 | 4 |
| CWE, manual links | 17 | 12 | 12 |
| CWE, manual links, and same element | 12 | 10 | 10 |
| CWE, all links | 23 | 12 | 12 |

14 of the 19 CWE entries have a manual OpenCRE topic.

**Readings, each with its limit.**

- The join on the Element ID finds most links and gives 110 wrong ones. It is a filter,
  not a link.
- The automatic CAPEC links do not carry a threat to its requirement on this case.
- The CWE chain with manual links is the one candidate that deserves a signed test.
  This run cannot rank it: the entries were chosen with the answer in view, the case is
  one, and the expected links are unsigned.
- The automatic CWE links add 6 wrong links and no correct one.

**A table for the whole package exists.** `framework-relationships-cwe-table.json` maps
each of the 24 STRIDE candidate rules and each of the 21 verbs to CWE entries. Its
SHA-256 is `ce7ee38324da79bde8f9b0b8ce3ff5b023cd54467b051705d9b6b83eaf86916d`. It was
frozen before any marking. It has no signed result.

---

## PART 4 — MITRE D3FEND as a source of types and links

D3FEND 1.6.0 is an OWL ontology. Its Turtle file is 3.9 MB, and it states the MIT licence.

| Measure | Value |
| --- | ---: |
| Triples | 47,397 |
| Named classes | 4,465 |
| Object properties | 220 |
| Classes at or below `DigitalArtifact` | 904 |
| Classes at or below `DefensiveTechnique` | 273 |
| Classes at or below `OffensiveTechnique` | 875 |
| Classes named for a CWE entry | 943 |
| Parse with rdflib | 1.2 s, 99 MB |
| OWL-RL closure with owlrl | 132 s, 248,271 triples, 259 MB |

### 4.1 It does not hold this service's concepts

No class has the label "external entity", "data store", "data flow" or "trust boundary".
No label holds the word "unknown". "Process", "database", "credential", "user account"
and "access token" are artifact labels.

**The corpus terms do not match its labels.** The corpus holds 34 distinct `technology`
values and 44 distinct fact subjects outside the graph.

| Terms | Exact artifact label | Share a word with a label | Upper median of labels shared |
| --- | ---: | ---: | ---: |
| 34 technology values | 1 | 20 | 27 |
| 44 fact subjects | 0 | 28 | 15 |

So code cannot assign a class by the label. A model must choose, and Part 5 measures that.

### 4.2 It does not link a design weakness to a requirement

28 of the 943 CWE classes have a `weakness-of` or `may-be-weakness-of` relation to an
artifact. All 28 concern code, such as memory access and user input functions. None of
the 19 CWE entries of case 01 has such a relation. 5 of them inherit one from CWE-287.

The route from a CWE entry through an artifact to a defensive technique therefore finds
0 of the 15 expected links.

A second route starts from artifact classes that the author chose for case 01. 19 of the
22 chosen names exist as classes. They reach 64 distinct defensive techniques, in 127
pairs of artifact and technique. The author read the list and found 3 of the 15 expected
requirements in it. No script computes that last figure. Most of the techniques detect,
isolate or restore, and a design requirement asks for none of those.

**Reading.** D3FEND connects an offensive technique, an artifact and an operational
defence. That is the link an ATT&CK-shaped framework needs. It is not the link between a
STRIDE threat and an ASVS requirement.

---

## PART 5 — The paid classification test

**The claim, in the terms of the experiment protocol: fresh model behaviour.** A free
check cannot answer it, because it concerns what a model does with a long list.

**The question.** Does a model give a stable type to a corpus term from a short list of
kinds, and from the full D3FEND artifact list?

**The falsifier, stated before the run.** Agreement with the full list is within 5
points of agreement with the short list.

**The design.**

- 78 corpus terms: the 34 technology values and the 44 fact subjects of 4.1. Each has
  one line of context from the corpus.
- **Arm B: 12 kinds** that the author wrote, each with a definition of one line, stated
  as a schema enum. The 12 are 11 kinds and `none-of-these`.
- **Arm A: 903 D3FEND artifact labels**, each with its definition cut to 120 characters,
  stated as a plain string and checked afterwards. 903 values cannot be an enum on this
  route: `MAX_GEMINI_ENUM_VALUES` is 100.
- Three runs of each arm. Vertex AI, `gemini-3.8-flash`, location `us`,
  `reasoning_effort="low"`, called through litellm outside the eval harness.

`framework-relationships-classification.json` holds the items, the kinds, the request
settings and each answer. It holds no D3FEND definition.

**The results.**

| Measure | 12 kinds | 903 classes |
| --- | ---: | ---: |
| Terms where all three runs agree, of 78 | 76 (97%) | 58 (74%) |
| Technology values, of 34 | 33 | 24 |
| Fact subjects, of 44 | 43 | 34 |
| Answers of `none-of-these`, of 234 | 3 | 13 |
| Distinct types used | 9 of 11 | 28 of 903 |
| Answers outside the list | — | 0 |

With the 903 classes grouped at depth 2 below `DigitalArtifact`, the runs agree on 61 of
78 (78%).

**The falsifier did not fire.** The difference is 23 points.

**Limits.**

- The test measures agreement between runs. No person marked an answer, so it does not
  measure correctness. A model can agree with itself on a wrong kind.
- The author wrote the 12 kinds after a read of the corpus terms. The kinds fit these
  terms by construction. Two of them, `data-or-document` and `network-or-zone`, were
  never chosen.
- One model, one reasoning level, one case set.
- `config/model_tiers.toml` names this model as the strong example of the Vertex
  vendor. The call did not go through a node of the graph, so the result says nothing
  about extraction as shipped.

**Cost.** 7 calls, $0.156 at list price ($0.75 for a million input tokens, $3.75 for a
million output tokens). The first call cost $0.062 and gave no complete answer: it ran at
the default reasoning level and stopped at its output limit after 15,986 output tokens,
15,360 of them reasoning tokens. The maintainer approved up to $1 for this test.

**The experiment ledger holds no row for it.** `evals/experiments/` records an
experiment of a quality audit against a failure signature of a report, with its spend
held to a recorded grant. This test addresses a design question, has no failure
signature, and ran outside the harness.

---

## PART 6 — One job with most of the popular threat frameworks

### 6.1 What "a popular threat framework" is

The names that a list of popular frameworks holds are four different kinds of thing.
Only some fit a Framework Package.

| Kind | Examples | What it does to a finding |
| --- | --- | --- |
| A set of categories over attacker action | STRIDE, the LINDDUN threat types, ATT&CK tactics and techniques, CAPEC, OWASP Top 10 | Classifies it |
| A catalog of requirements | ASVS, NIST SP 800-53, a corporate standard | Needs a ruling or a link for each unit |
| A process method | PASTA, OCTAVE, Trike, VAST | Nothing. It says how to run a threat model, and this service's pipeline is such a process |
| A scoring method | DREAD, CVSS, FAIR | Adds an axis to it |

So a process method is not a lane, and a scoring method is not a framework of findings.

### 6.2 Cost

`katra.budgets._framework_calls` gives the most calls of one framework: its lanes times
`lane_calls`, plus two times `MAX_CRITIC_BATCHES`, which is 20.

| Package | Lanes | Calls for each lane, at most | Calls, at most |
| --- | ---: | ---: | ---: |
| STRIDE | 6 | 10 | 100 |
| ASVS | 17 | 1 | 57 |

A typical job makes one call for each lane and one critic batch for each framework.

**Assume a job that selects five frameworks, with one lane for each category.** STRIDE
has 6 lanes, LINDDUN 7 threat types, ATT&CK Enterprise 15 tactics, OWASP Top 10:2025 has
10 categories, and ASVS 17 chapters. That is 55 lanes against 23 today, and five critics
against two. With one call for each new lane, the most calls of the five frameworks
together is 309, against 157 today. Each call reads the whole rendered sources, so the
reserved tokens grow by the same factor.

The lane counts for the three new frameworks are an assumption of this record. No
package exists for them.

### 6.3 Repeated findings

One weakness, such as an internal call with no encryption, would appear as a STRIDE
information disclosure threat, a STRIDE tampering threat, a LINDDUN data disclosure
threat, an ATT&CK technique and an ASVS ruling. Each framework has its own critic, so
one weakness can get five verdicts and several severities. Only the Element ID joins them.

Case 01 gives one datum: 13 of its 19 STRIDE reference threats have an expected ASVS
requirement about the same weakness. The links are unsigned.

**The glossary already takes a position.** Under **Critic**, a claim that two frameworks
both make is not a duplicate. It is two methods that reach one place, and that is a
result. Any design below must keep that position or reopen it openly.

### 6.4 Two roles in one package

A package couples two roles today.

- **A lens.** Lanes, rules and notes that help an agent find something.
- **A classification.** The framework's own name for what the agent found.

With many frameworks selected, the lenses overlap, and most classifications are a table
over a finding that another lens already made. `LANES_OF_VERB` in the STRIDE record is
such a table: it gives the lanes of a threat from its verb.

### 6.5 Three options

**Option A. One package for each framework, as today.** Cost grows with each framework,
and findings repeat. It is simple, and it is what the code does. It keeps each
measurement that exists.

**Option B. One shared finding, many views.** Discover once through the union of the
lenses. Code gives each finding shared identifiers. Each category framework becomes a
view through a table. The risk is large: the lanes are measured machinery for recall,
and STRIDE has **Baseline**s behind it. A merged set of lenses has no measurement. It
also contradicts the glossary's statement that frameworks do not see each other.

**Option C. Three kinds of framework.** This is the author's recommendation.

- **A discovery package**, as today, for a framework that needs its own judgement:
  STRIDE, ASVS, and LINDDUN when it lands.
- **A view**, which only classifies the findings of the discovery packages through a
  table: OWASP Top 10, an ATT&CK tactic, a corporate list of categories. It adds no lane
  and no critic.
- **A reference standard**, which a finding links to through the crosswalk of Part 7.

Under option C, code writes the shared identifiers. A reader correlates two findings by
the Element ID plus a shared identifier. Nothing merges them, and no shared identifier
enters claim identity (`docs/agents/claim-identity.md`).

**Costs and conflicts of option C.**

- A view is not a Framework Package as the glossary defines one: a package's lanes are
  non-empty. A view needs a definition and a term of its own.
- A view inherits each miss of the discovery packages. A job that selects only views has
  nothing to classify.
- ATT&CK as a view of design findings is untested. Part 4 shows that its natural links
  are operational.
- The correlation is new report content, and no eval scores it.

### 6.6 Extraction follows the selection

**Recommendation.** Extract a kind of node or fact only where a selected package
declares that it reads it. The capability reader already works this way. A job that
selects STRIDE alone then spends nothing on a kind that only a privacy framework reads.

---

## PART 7 — Which standard fits which link

Each row is a recommendation with its evidence state. None is ruled.

| Link | Candidate | Evidence in this file |
| --- | --- | --- |
| Threat to design requirement | CWE, with OpenCRE's manual links | Part 3. One case, unsigned, biased toward CWE |
| Technique to artifact to operational defence | D3FEND with ATT&CK | Part 4. The relations exist. No test on a case |
| Requirement to requirement, across two standards | OpenCRE | Not tested. OpenCRE holds ASVS 4.0.3 and not 5.0.0 |
| The form of a crosswalk file | The relationship styles of NIST IR 8477, and the OSCAL Control Mapping Model | Not tested. Both were read. The OSCAL reference for release v1.2.3, its latest release, lists six relationship values: `equivalent-to`, `equal-to`, `subset-of`, `superset-of`, `intersects-with` and `no-relationship` |
| Privacy actions | MITRE PANOPTIC | Not tested. Its licence was not found |
| The name of a kind | coreLang for identity, data and infrastructure. CycloneDX for software parts. A D3FEND class ID for export | Part 2 and Part 5 |
| Finding to an 800-53 control | A table from a ground to a control. The CTID map where an ATT&CK technique is known | Part 9. Unsigned, and the replay data is not in git |
| The form of a catalog and of a selection from it | An OSCAL catalog and an OSCAL profile | Part 9. The NIST files were read. No import exists |

**A corporate standard is a catalog of requirements.** It fits the reference standard
kind where a link is sufficient, and the discovery kind where each unit needs a ruling.
Part 9 measures the link for NIST SP 800-53. Part 10 lists the choice as open.

---

## PART 8 — Integration and maintenance: the current model against D3FEND

The maintainer asked for this comparison.

### 8.1 How much depends on the current model

| Measure | Count |
| --- | ---: |
| Python files under `src/` that import `katra.system_model` | 57 of 174 |
| Under `webapp/` | 4 of 35 |
| Under `evals/`, without `evals/runs` and `evals/experiments` | 43 of 107 |
| Under `tests/` | 102 of 404 |
| Corpus `model.json` files | 22 |
| JSON files under `evals/baselines` | 164 |

The report schema is at version 4.9, and the flow ID rule has two versions. Each stored
model and each stored report follows those versions.

### 8.2 How D3FEND fits extraction

- A Gemini row keeps an enum of at most 100 values, so a list of 903 classes is a plain
  string that code checks after the call.
- `uv.lock` holds no RDF library. D3FEND inside the service adds one.
- D3FEND has no `unknown`, no **Assumption** and no citation. This service needs all
  three on each element.

### 8.3 How stable D3FEND is

Seven releases exist, 1.0.0 to 1.6.0.

| Release | Named classes | Artifacts | `owl:deprecated` marks | Class names absent from 1.6.0 | Artifact names that are not artifacts in 1.6.0 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1.0.0 | 3,258 | 717 | 143 | 12 | 8 |
| 1.1.0 | 3,429 | 817 | 143 | 93 | 48 |
| 1.2.0 | 3,495 | 833 | 144 | 16 | 9 |
| 1.3.0 | 4,279 | 860 | 199 | 2 | 3 |
| 1.4.0 | 4,369 | 896 | 199 | 8 | 4 |
| 1.5.0 | 4,455 | 903 | 226 | 4 | 2 |
| 1.6.0 | 4,465 | 903 | 232 | — | — |

The 28 classes that the model chose in Part 5 are stable. 26 exist in 1.0.0 with the
same ID, label and parents. Two were added later, and all 28 are unchanged since 1.3.0.

But names do leave. Between 1.3.0 and 1.6.0 the class `User` left the artifact tree, and
`NetworkService` was removed.

### 8.4 Reading

**Recommendation: use D3FEND as reference data, not as the internal model.**

- **As the internal model**, D3FEND changes each importer of 8.1 and each stored model.
  The service still needs its own layer for `unknown`, assumptions and citations. Each
  release can remove a class that a stored model names.
- **As reference data**, D3FEND needs one table from a kind to a class ID, and one lint.
  The lint checks each ID against the pinned release: the class exists, it is not
  deprecated, and it is still an artifact. An update of the pin is then one reviewed
  change.

---

## PART 9 — NIST SP 800-53, OSCAL and a control for a finding

The maintainer asked: "Would a common OSCAL layer support both 800-53 and arbitrary
company standards, and what value would assessing against 800-53 hold?"

In this part, "800-53 control" means a control of the NIST catalog. It is not a
**Control** of this service, which is an owner's record of a protection.

### 9.1 What 800-53 is in OSCAL

NIST publishes the catalog and its baselines in OSCAL, in `usnistgov/oscal-content`. The
project is in the public domain, with a CC0 dedication.

| Measure | Value |
| --- | ---: |
| Catalog release, and its OSCAL version | 5.2.0, on OSCAL 1.2.3 |
| Families | 20 |
| Controls, and control enhancements | 324, and 872 |
| Of both, withdrawn | 182 |
| Entries in the LOW, MODERATE, HIGH and PRIVACY baselines | 149, 287, 370, 96 |
| Of those, in the families AC, AU, IA, SC, SI and CM | 62, 146, 187, 17 |

A baseline here is a NIST selection of entries, published as an OSCAL profile. It is not
a **Baseline** of this service. A control holds four
kinds of part: a statement, guidance, an assessment objective and an assessment method.
A statement can hold a parameter that the organisation defines. IA-5 is an example: the
interval for a change of authenticators is such a parameter.

**Reading.** The same three OSCAL models fit a corporate standard: a catalog for its
units, a profile for a selection, and the mapping model of Part 7 for its links. OSCAL
does not say when a control applies to a design, and it has no `unknown` state. Those
stay with this service.

### 9.2 Public maps from a finding to an 800-53 control, on case 01

**The expected controls.** Before a read of the map data, the author wrote one to three
expected base controls for each of the 19 reference threats of case 01, and chose ATT&CK
techniques for 16 of them. Three repudiation threats have no technique.
`framework-relationships-800-53-links.json` holds both. They are unsigned. A threat
counts as found where a route gives one of its expected controls.

**OpenCRE.** It holds 300 entries for 800-53, all with manual links, on 66 topics. 4 of
those topics also have a manual CWE link, and 6 have an ASVS link. The count joins on the
same topic and does not follow the topic tree. So OpenCRE alone does not carry a CWE
entry or an ASVS requirement to an 800-53 control.

**The CTID Mappings Explorer.** Its file for ATT&CK 16.1 and 800-53 Rev 5 holds 5,314
`mitigates` rows, for 470 techniques and 109 base controls. It is Apache-2.0.

| Route | Threats with a control, of 19 | Expected control found, of 19 |
| --- | ---: | ---: |
| ATT&CK technique to control, CTID | 16 | 12 |
| D3FEND, from a chosen artifact | 16 | 3 |
| D3FEND, from the ATT&CK technique | 12 | 3 |

D3FEND 1.6.0 holds 117 individuals for 800-53 controls. They link 41 techniques to 33
base controls.

**The CTID route finds the control and does not select it.** It gives 369 links for 16
threats, with an upper median of 25 controls for one threat. One control, SI-4, mitigates 375
of the 470 techniques. With the rarest control first, the expected control is among the
first three for 5 of the 16 threats.

### 9.3 A table from a ground to an 800-53 control

**The idea.** A **Ground** of a finding names a fact or an attribute. A table gives each
one the base control that the fact is about. Code then reads the controls of a finding
from its grounds, with no model call.

**The table is the author's and is unsigned.** `framework-relationships-control-table.json`
holds it. It covers each of the 55 predicates: 50 have a control, and 5 state a fact
that is not a control. It covers 8 attributes, and 5 have a control. `authentication`
gives IA-2 where the source of the flow is a human external entity, and IA-9 otherwise.
Code decides that from the model. The table names 29 distinct controls. Each one exists
in the catalog, and none is withdrawn.

**The replay uses a sweep that git does not track.** The data is the local folder
`evals/runs/20261024T-sonnet-medium-sweep`: 13 report files at report schema 3.2, with
374 STRIDE findings. `evals/runs/` is in `.gitignore`. A reader of the repository cannot
run this part of the probe. The numbers below are therefore the author's record and not
evidence that the repository holds.

| Measure | Findings, of 374 |
| --- | ---: |
| With one control or more | 366 (97%) |
| With one, two, three and four controls | 171, 152, 35, 8 |
| With grounds on an unknown value only | 249 |
| With a control from a stated absence | 28 |
| With a control from a fact row | 93 |

**A fit rule, also the author's and unsigned,** says which controls answer a threat of
each STRIDE category. `FITS` in `probe_framework_controls.py` states it: a control fits
where its ID starts with one of the strings of the category.

| Category | Findings with a control that fits |
| --- | ---: |
| Spoofing | 49 of 54 |
| Tampering | 70 of 75 |
| Information disclosure | 96 of 110 |
| Elevation of privilege | 33 of 37 |
| Repudiation | 21 of 52 |
| Denial of service | 8 of 46 |
| All | 277 of 374 |

**Readings.**

- A ground names the control whose absence makes the threat possible. That is not
  always the control that mitigates the threat. A flood that rests on an unknown
  `authentication` gets IA-9 and not SC-5. Repudiation and denial of service show it.
- A second small table, from a verb or a candidate rule to a typical control, would
  cover that case. No such table exists.
- Three controls carry most of the result: IA-9 on 218 findings, SC-8 on 143 and IA-2
  on 76. 249 findings rest on an unknown value only, so most controls here say "this is
  not stated" and not "this is absent".
- The committed **Baseline**s hold no assertion ground, so they cannot test the 55
  predicate rows. The sweep holds such grounds on 93 findings.

### 9.4 Reading

**Recommendation: use OSCAL as the import and export format for catalogs, profiles and
mappings. Use 800-53 first as a catalog that a finding links to, not as a framework that
this service rules on.**

- A link to an 800-53 control gives a finding a name from a public catalog, which an
  OSCAL mapping can then relate to a corporate standard.
- A ruling on each 800-53 control needs facts that a design often does not state. 62 of
  the 149 LOW entries are in the six families AC, AU, IA, SC, SI and CM. The author
  chose those six as the families that a design can speak to.
- The ground table is the low-cost way to the link. It needs a signed check before a
  report shows its output.

---

## PART 10 — Target, and the decisions that stay open

### 10.1 The target that this record recommends

Each item is a recommendation.

1. **Keep the five element types as the base.**
2. **Replace the fixed list with a table of node kinds and relation kinds**, in the way
   `REGISTRY` holds predicates: one central table that the service owns. Each package
   declares what it reads. A kind enters only where a rule or a path reads it, and where
   the corpus shows that extraction recovers it. ADR 0010 gives the reasons for a
   central table.
3. **First kinds: identity, credential and data asset.** The assertion layer and the asset
   tags hold part of each today.
4. **Make `authorization-grant` point to an element by ID.** That closes the gap of 1.2.
5. **A model chooses from a short list of kinds. A table maps each kind to a class of a
   standard.** Part 5 is the evidence, with its limits.
6. **An attack path is steps and guards, computed by code.** A step is a threat finding,
   with what the attacker needs before it and holds after it. Code writes both from the
   verb and the attacker position. A guard is a requirement ruling. No prototype exists.
7. **Keep policies, staff and suppliers out of the System Model**, as #483 recommended
   for human process facts.

"Node kind", "relation kind", "view", "reference standard" and "attack path" are not
glossary terms. A ruling that adopts one must define it in `GLOSSARY.md`.

### 10.2 Open decisions

This record rules none of them.

1. Is an attack path a set of steps and guards that code computes?
2. For a corporate standard: link findings to it, or rule on each of its units?
3. For a job with many frameworks: option A, B or C of 6.5?
4. Which node kinds come first, and what is the rule for a new entry in the table?
5. Does a person mark the sheet of 80 pairs, and under which procedure?

---

## PART 11 — What would falsify this

**The CWE recommendation falls** if a marking that a person signs shows that the CWE chain gives
mostly wrong links on cases that the author did not see when the table was frozen.

**The table of kinds falls** if a model run on corpus cases recovers a new kind poorly,
or if a new kind lowers the scores of the five types that exist.

**The short list of kinds falls** if the classification test on a second model reverses
the result, or if a person marks the answers and finds that the 12 kinds are stable but
wrong.

**Option C falls** if a view over STRIDE findings leaves a category of its framework
empty on cases where a discovery lane for that framework finds a threat. Option B falls
if a merged set of lenses loses STRIDE recall against a Baseline.

**The D3FEND reading falls** if a later release links design weaknesses to artifacts, or
if a framework that this service adds needs operational defences as its units.

**The ground table falls** if a signed check of its rows, or a replay on tracked data
with assertion grounds, shows that the control of a ground is mostly not a control that
a reviewer accepts for the finding.

**The attack path shape falls** if a prototype shows that verb and attacker position do
not decide what the attacker holds after a step.

---

## Framework parity

Stated as properties, so that each answer holds for a package that does not exist yet.

- **A framework whose candidate rules read typed facts** gains from a relation that
  points to an element. STRIDE is the measured case: its rules read 10 of the 48
  predicates with no field.
- **A framework whose claims carry a catalog identifier** needs no shared identifier to
  decide identity. A crosswalk gives such a claim links to the findings of other
  frameworks and changes no ruling. ASVS is the measured case: its rules read no
  predicate, and it is the target of each chain in Part 3.
- **A framework whose unit of analysis is an interaction** between a person and a
  system needs identity and data as things. LINDDUN is the open candidate (#170). The
  kinds of 10.1 are what it would read first.
- **A framework that only classifies** adds no lane, no critic and no call. It is not a
  package under today's definition.

Each number in Part 6 depends on `PACKAGES`. A new package changes the arithmetic, as
`docs/agents/framework-parity.md` says for the fan-out.

## Licensing

Nothing in this file or in the files beside it reproduces a sentence from a governed
source.

- **ASVS.** The files cite requirements by ID only. `probe_framework_crosswalk.py`
  prints IDs and no requirement text. The mapping file of the OWASP ASVS repository is
  read at run time and is not in this repository.
- **CAPEC and CWE.** Cited by ID only.
- **OpenCRE.** Its repository states CC0-1.0. Its records are read at run time and are
  not in this repository.
- **D3FEND.** Release 1.6.0, from `https://d3fend.mitre.org/ontologies/d3fend.ttl`. The
  file states the MIT licence, and the site refers to its Terms of Use. This repository
  holds no D3FEND file and no D3FEND definition. The classification data holds class
  labels that the model returned, as short identifiers.
- **NIST SP 800-53 in OSCAL.** `usnistgov/oscal-content` states the public domain and a
  CC0 dedication. The files are read at run time and are not in this repository. The
  two data files of Part 9 hold control IDs only.
- **CTID Mappings Explorer.** Apache-2.0. Its file is read at run time and is not in
  this repository. ATT&CK techniques appear here by ID only.
- **coreLang.** Apache-2.0. Its asset names appear here as identifiers.
- **Corpus text.** Each item of the classification data quotes a short span of a corpus
  case, which this repository already holds.

If a later change imports a published vocabulary as data, that data needs a
`CONTENT_LICENSE` entry, a `THIRD_PARTY` entry and a `NOTICE` section, as
`docs/agents/licensing.md` says.

## Provenance

All work has the date 2026-12-24.

| Evidence | Recompute with | Reads |
| --- | --- | --- |
| Parts 1, 6.2 and 8.1, the two counts of corpus terms in 4.1, and the enum limit and the lock file fact of 8.2 | `probe_framework_model.py` | The repository at `7cf2bf8` |
| Part 3 | `probe_framework_crosswalk.py` | The OpenCRE API and the OWASP mapping file, as served on 2026-12-24 |
| Parts 4 and 8.3 | `probe_framework_d3fend.py` | D3FEND releases 1.0.0 to 1.6.0 |
| Part 5 | `probe_framework_classification.py` | `framework-relationships-classification.json` |
| Parts 9.1, 9.2 and the table check of 9.3 | `probe_framework_controls.py`, and `probe_framework_d3fend.py` for the two D3FEND routes | NIST SP 800-53 Rev 5.2.0 in OSCAL, the CTID file for ATT&CK 16.1, OpenCRE |
| The replay of 9.3 | `probe_framework_controls.py` with a sweep folder | `evals/runs/20261024T-sonnet-medium-sweep`, which git does not track |

The crosswalk numbers depend on what OpenCRE serves. A later run can differ.

Part 2 comes from each project's page or source. The ATT&CK tactic count of 6.2 comes
from the ATT&CK site, which named content version 20.2. The OWASP Top 10 count comes from
its 2025 edition. The OSCAL relationship values of Part 7 come from
`https://pages.nist.gov/OSCAL-Reference/models/v1.2.3/mapping/json-definitions/`.

The replay numbers of 9.3 cannot be recomputed from the repository, because the sweep is
a local folder. They were recomputed once on the author's machine with the probe.

Five figures have no script: the 3 of 15 in 4.2, the two reads of 4.2 that all 28
relations concern code and that CWE-287 is the parent of the five, the lane counts of the three new
frameworks in 6.2, and the first-call settings in Part 5, which the data file records as
the author gave them.

The author of the record chose each mapping and each list that a probe names as chosen.
No person signed a measurement, a mapping or an expected link in this file.
