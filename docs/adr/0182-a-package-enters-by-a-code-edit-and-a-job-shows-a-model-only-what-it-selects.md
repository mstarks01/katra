# 182. A package enters by a code edit, and a job shows a model only what it selects

- **Status**: accepted
- **Date**: 2026-12-25
- **Effort**: [#2923](https://github.com/mstarks01/katra/issues/2923), a part of
  [#2913](https://github.com/mstarks01/katra/issues/2913). It records rules 7, 8
  and 11 of the
  [second statement of record](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053677107),
  the [ruling on decision 4](https://github.com/mstarks01/katra/issues/2913#issuecomment-8049488427),
  the [ruling on decision 6](https://github.com/mstarks01/katra/issues/2913#issuecomment-8049274326),
  the [ruled text of rule 8](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050975446),
  the [ruling on the Evidence Catalog](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053839094)
  and the maintainer's rulings of 2026-12-25 on refinements 4 to 7 of the
  [answer to the final review](https://github.com/mstarks01/katra/issues/2913#issuecomment-8054321508).
- **Amends**: [ADR 0010](0010-package-cannot-extend-the-evidence-catalog.md),
  whose second test gives each entry to each lane of each framework: a lane
  gets an **Assertion** only where a selected package reads its predicate;
  [ADR 0042](0042-every-predicate-states-its-reader.md), whose table of
  predicate readers becomes a declared class for each predicate, from which
  the service derives the readers of a predicate and the vocabulary of a job;
  [ADR 0086](0086-a-separate-reader-states-the-capabilities-a-source-states.md),
  whose reader table and enum come from the vocabulary of the job and not from
  the whole capability table;
  [ADR 0051](0051-a-requirement-applies-by-a-rule-over-capabilities.md),
  where a present child makes its parent present for each package: a child
  does so only where a package that the job selects reads it;
  [ADR 0047](0047-the-critic-asks-a-kind-of-question-about-an-element.md),
  whose critic gets each Question Kind of the table: a critic gets each
  Question Kind that has a part that its own package reads;
  [ADR 0079](0079-a-new-analysis-can-carry-an-earlier-job-s-answers.md), whose
  new job takes each carried answer that its questions ask: a carried answer
  outside the selection of the new job is set aside and kept. The section
  "The state of each rule" says which change holds now.
- **Relates to**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  whose typed graph API is the interface that a consumer reads;
  [ADR 0180](0180-a-fact-an-assertion-an-observation-a-projection-and-a-question-stay-apart.md),
  whose **Fact** has the three parts that rule 6 names;
  [ADR 0181](0181-a-relationship-is-the-row-that-states-it-and-a-mention-keeps-its-wording.md),
  whose `relationship` subject type a later code edit adds to the closed
  `SubjectType`;
  [ADR 0063](0063-a-conjunction-names-one-party-through-its-parent.md), on
  a parent Capability;
  [ADR 0117](0117-each-question-kind-facet-is-a-predicate.md), on the parts of
  a Question Kind;
  [ADR 0074](0074-each-framework-has-its-own-question-limit.md), whose
  questions already follow the selection;
  [ADR 0095](0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md),
  on the closed sets of a stored record, which stay wide.
- **Amended by**: the maintainer's
  [ruling of 2026-12-28 on names](https://github.com/mstarks01/katra/issues/170#issuecomment-8160765517),
  under which a new privacy fact takes its name from the W3C Data Privacy
  Vocabulary 2.3 where a term fits
- **Amended by**: the maintainer's
  [ruling of 2026-12-28 on links](https://github.com/mstarks01/katra/issues/3105),
  under which one data file links the terms of katra to three standards
- **Amended by**: the maintainer's rulings of 2026-12-28 on
  [#3000](https://github.com/mstarks01/katra/issues/3000),
  [#3111](https://github.com/mstarks01/katra/issues/3111) and
  [#3112](https://github.com/mstarks01/katra/issues/3112), under which the work
  for a third package starts before that package exists, a test in place of
  a filter holds two of the rules, and the instruction digest covers each output
  schema
- **Amended by**: the maintainer's rulings of 2026-12-31 on
  [#3182](https://github.com/mstarks01/katra/issues/3182), under which a
  **Linked Job** selects a framework that its parent did not (rule 4)
- **Amended by**:
  [ADR 0187](0187-the-rules-of-a-framework-are-data-in-rego-and-a-rule-folder-is-untrusted.md),
  under which the condition and the texts of a **Candidate** rule are data, and
  not a code edit (rule 1)
- **Evidence**: the comments on #2913:
  [test 20](https://github.com/mstarks01/katra/issues/2913#issuecomment-8046792715),
  [test 26](https://github.com/mstarks01/katra/issues/2913#issuecomment-8049409066),
  [test 27](https://github.com/mstarks01/katra/issues/2913#issuecomment-8050473807),
  [experiment 30](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053657869),
  [experiment 31](https://github.com/mstarks01/katra/issues/2913#issuecomment-8053346558),
  the [final architecture review](https://github.com/mstarks01/katra/issues/2913#issuecomment-8054174979)
  and the [answer to it](https://github.com/mstarks01/katra/issues/2913#issuecomment-8054321508).
  No person signed a measurement, and no model ran.

## Context

`PACKAGES` in `katra.frameworks` holds two **Framework Packages**. A developer
adds a package in one reviewed change. The change edits closed sets and tables
in core files: `FrameworkName`, `PACKAGES`, `SCHEMAS`, `CONTENT_LICENSE`,
`PredicateName` with `REGISTRY`, `SubjectType`, `CapabilityKey` with
`CAPABILITIES`, `QuestionKindName` with `QUESTION_KINDS`, and the rows that
the service needs before a job can select the package.

Many inputs of a model come from the whole of each table, and not from the
packages that a job selects. Experiment 31 added a third package with
placeholder text and did not select it. On `main`, that package changed 63
surfaces of each job. Among them are the prompt and the schema of the
assertion pass, and the table and the schema of the capability reader. The
prompts and the schemas of the critic and of the re-ask changed too, and so
did the instruction digest and each execution fingerprint. With rows of its added predicates in the catalog, each of 6 STRIDE lane
prompts and 17 ASVS lane prompts also changed.

Today no present output depends on this. STRIDE and ASVS together read 55 of
55 predicates and 166 of 166 Capability keys. STRIDE alone reads no Capability
key, and a job that selects it alone runs no capability reader. So no table that
a present job shows to a model holds a value that its selection does not read.

**The preparation for a third package does not wait for that package**, by the
maintainer's ruling of 2026-12-28:

> As long as the work can be done to prepare for a third package without
> affecting existing report quality, it should be done.

> What I mean by not affecting existing report quality is that it should not
> result in a regression, but paid runs are a possibility to confirm.

**A test, and not a filter, holds the two rules that keep the facts of an
unselected package out of a job**, by the maintainer's ruling of 2026-12-28.
These are rules 6 and 7. The maintainer accepts two costs. The author of a third
package builds the filter when the test fails. An answer or a **Control** can still
store a fact that no selected package reads.

### The state of each rule

| Rule | State on `main` | What holds it, or what it waits for |
| --- | --- | --- |
| 1. A package is a code edit | Holds, except for the **Candidate** rules of STRIDE (ADR 0187) | The three lints that rule 1 names |
| 2. Data needs no core edit | Holds for a table | `tests/test_standards_links.py`. No loader for a data file of concepts exists. |
| 3. A class for each predicate | Holds | The package gate and `tests/test_predicate_readers.py` |
| 4. An unselected package changes no input of a model | Holds for the questions, for a job that continues another, for a **Linked Job**, for the carried answers, for the assertion pass, for the capability reader, for the critic and its re-ask, and for the instruction digest | The code that rule 4 names, `tests/test_reuse_answers.py`, `tests/test_linked_framework.py` and `tests/test_job_vocabulary.py` |
| 5. The shared limits stay | Holds | It needs no code |
| 6. A Capability key belongs to no package | The key names no package. A test guards the parent of a field row. | `tests/test_field_capabilities.py`. `tests/test_job_vocabulary.py` holds that the capability reader states only an active key. |
| 7. The Evidence Catalog follows the selection | Holds for the rows of the assertion pass. Each package reads each predicate, so no other row is outside a selection. | The gate, `tests/test_job_vocabulary.py` and `tests/test_predicate_readers.py` |
| 8. A critic gets the kinds of its package | Holds | `tests/test_job_vocabulary.py` |
| 9. The digest covers each output schema | Holds for each schema that a node of the graph sends, except the schema of the join, which holds the refs of one job | `tests/test_graph.py::TestTheInstructionDigest` and `tests/test_diagram_model.py` |

## Decision

### 1. A Framework Package stays a manual, reviewed code edit

A developer adds a package and edits the closed sets in one reviewed change.
The reason: experiment 30 compared the manual edit with central declarations
and with generated code, and each alternative lost a check that `main` has.

> **Amended 2027-01-01 by
> [ADR 0187](0187-the-rules-of-a-framework-are-data-in-rego-and-a-rule-folder-is-untrusted.md).**
> The **Candidate** rules of a package can be a folder of data, which katra checks
> as untrusted input each time it loads or runs it. The rules of STRIDE are such a
> folder. Each other part of a package, and the registration of a package, stays a
> reviewed code edit.

The sets that feed an identity stay closed. Each set has its reason:

| Set | Why it stays closed |
| --- | --- |
| `FrameworkName` (`katra.claims`) | Each **Claim** and each **Report** holds the name, and 308 annotation sites let `mypy` check it. |
| `PredicateName` with `REGISTRY` (`katra.assertions`) | A predicate is a part of `assertion_id` and of the output schema of the assertion pass (`CatalogProposal`). |
| `SubjectType` (`katra.assertions`) | A subject type is a part of each assertion ID, and two pydantic fields enforce it when a record loads. |

Experiment 30 found three sites of the manual edit where a mistake made
nothing fail. Three lints of #2919 now hold them:

- `tests/test_capabilities.py::test_the_key_type_holds_every_row` and
  `tests/test_question_kinds.py::TestTheTable::test_the_name_type_holds_every_row`
  hold `CapabilityKey` and `QuestionKindName` to their tables;
- `tests/test_assertions.py::TestTheRegistryAnswersItsVocabularies::test_a_change_of_the_content_steps_the_version`
  holds a digest of `REGISTRY` to `REGISTRY_VERSION`;
- `tests/test_assertions.py::TestSubjectIdentity::test_every_prefix_fits_the_plain_element_id_pattern`
  holds each subject prefix to the pattern of an **Element ID**.

> **Amended 2026-12-28.** The name of a new privacy fact comes from the W3C
> Data Privacy Vocabulary (DPV) 2.3 where a term of DPV fits. Each definition
> is in our own words. Each present name stays. The person whom the data is
> about gets the name `data-subject`, and `principal` keeps its meaning of an
> actor. The reason: a study of 2026-12-28 compared the terms of two standards
> with the 36 facts that the LINDDUN threat trees need. DPV has an exact term for
> 15 facts, a broader term for 14, a narrower term for 2 and no term for 5.
> The development branch of CycloneDX 2.0 has an exact term for 5. No person
> reviewed those matches.

### 2. Data needs no core edit

Data is a file with a lint, and it adds no package and no edit to a closed
set. Data is one of three things:

- a versioned data file of concepts and their relationships;
- a table that maps one set of names to another;
- a table from which code computes a projection or a recommendation for a
  **Claim**.

Today no loader for a
versioned data file of concepts exists, and `check_unit` in `katra.frameworks`
reads `PACKAGES` only.

> **Amended 2026-12-28.** `docs/standards-links.toml` is a table of the second
> kind. It has a row for each predicate, each subject type and each Capability
> key. A row can link to DPV 2.3, to MITRE D3FEND 1.6.0 and to a pinned commit
> of the CycloneDX 2.0 development branch. An empty row says that no term
> matches. People read it. No job loads it and no model reads it, so it changes
> no prompt, no schema and no fingerprint. The links are not a field of
> `REGISTRY`, because a digest holds the content of that table to
> `REGISTRY_VERSION`. `tests/test_standards_links.py` holds the file to the three
> registries.

### 3. A package declares a class for each unprojected predicate, and the service derives the readers

**A package declares a class for each predicate: `required`, `evidence` or
`unused`, in a field that code reads**, by the maintainer's ruling of
2026-12-25. The class covers only the 48 predicates of
`unprojected_predicates()`, which project into no attribute. A predicate that
projects into an attribute of an **Element** reaches each package through the
**System Model**, so it has no class.

| Class | Meaning | A read |
| --- | --- | --- |
| `required` | Code of the package uses the predicate: in a rule, in an applicability rule, or where it ranks questions. | Yes |
| `evidence` | Only a model reads the predicate, through a lane of the package. | Yes |
| `unused` | The package has no use for the predicate. | No |

**A predicate that the `informed_by` of a rule names is `required`**, by the
maintainer's ruling of 2026-12-25, because the code that ranks questions
reads it.
Both `required` and `evidence` count as a read. So the line between the two
changes no filter and no fingerprint.

A package also declares the **Capabilities** that it reads. A shared
definition does not name its readers. The service derives the readers of each
predicate and of each Capability key from the declarations.

**Each present package starts with no `unused` predicate.** A predicate is
`required` where code of the package uses it, and `evidence` in each other
case. Over the 48 predicates of `unprojected_predicates()`:

| Package | `required` | `evidence` | `unused` |
| --- | ---: | ---: | ---: |
| STRIDE | 43: 10 that a rule ID in `PREDICATE_READERS` reads, 32 that the `informed_by` of `rules.toml` names, and `represented-by`, which rule code reads | 5: `administrative-authority`, `authorization-grant`, `credential-custody`, `credential-lifetime` and `tenant-ownership` | 0 |
| ASVS | 27, each named in `INFORMED_BY`. Its applicability rules read Capabilities and no predicate. | 21 | 0 |

The ASVS prior names no **Question Kind**, so its `INFORMED_BY` rows move no
early question today (`MOVES_THE_EARLY_ORDER` in
`tests/test_rule_informed_by.py`). The ruling counts them as `required`.
The vocabulary of a job that selects ASVS is the whole installed vocabulary. A
job that selects STRIDE alone reads each predicate and no Capability key, and it
runs no capability reader. No output and no fingerprint moves from this rule.

**A predicate becomes `unused` only by a change that a person reviews, for
one package at a time.** The reason: the code shows what a rule reads, and it
does not show what a lane needs. A classification from the code alone marks
the 21 ASVS `evidence` predicates `unused`, because no code of that package
reads them. The second factor requirement (`mfa-requirement`) and credential
rotation (`credential-rotation`) are among the 21, and a lane that rules an
authentication requirement can need each of them. That count is evidence, not
a declaration.

**The declared class is the one place that says whether a package reads a
predicate.** The `informed_by` of each rule says which rule a predicate
informs, because a class for each predicate cannot carry a link from a rule to
a predicate. Three places link a predicate to the code of a package:

- `PREDICATE_READERS` gives the rule ID of each rule that reads a predicate
  (ADR 0042).
- The `informed_by` of a rule is in `rules.toml` for STRIDE (ADR 0187) and in the
  table `INFORMED_BY` for ASVS. It gives the predicates whose fact bears on the
  rule's finding. The early list ranks a Question Kind from it.
- `rules.rego` of STRIDE reads `represented-by` directly.

**A test holds the class and `informed_by` together**, because two tables then
state one fact in part (`docs/agents/one-rule-one-reader.md`). For each
package, each unprojected predicate that the `informed_by` of a rule names has a class
that is not `unused`, and that class is `required`. An `informed_by` also names
projected predicates, such as `internet-exposure`, and the test does not apply
to them. The test is
`tests/test_predicate_readers.py::test_a_predicate_that_a_rule_is_informed_by_is_required`.

Today:

- `FrameworkPackage.predicate_classes` gives a class for each predicate of
  `unprojected_predicates()`, and `FrameworkPackage.predicate_readers` names
  each **Candidate** rule that reads one of them. ASVS names no rule.
- `Claim.capability_keys()` of a package's record gives the Capability keys
  that its applicability rules read. ASVS reads 163 keys, and their parents
  make 166. STRIDE reads none.
- A predicate that projects into an attribute of an **Element** reaches each
  package through the **System Model**.
- `frameworks.readers_of_predicates` and `frameworks.readers_of_capabilities`
  derive the readers of a predicate and of a Capability key.
  `frameworks.vocabulary` reads both, and gives the active predicates and the
  active Capability keys of a selection.

### 4. A package that a job does not select changes nothing that the job shows to a model

For fixed inputs, a fixed selection and fixed shared definitions, a package
that is installed and not selected leaves each of these unchanged:

- the prompts;
- the schemas that a model is given;
- the inputs of each rule;
- the evidence that a lane can cite;
- the questions;
- the fingerprint of the run.

**The service keeps two vocabularies and the effective facts apart**, by the
maintainer's ruling of 2026-12-25. A vocabulary holds only values of closed
sets:

| Part | What it holds | Who reads it |
| --- | --- | --- |
| Installed vocabulary | Each value of each closed set that the build carries | Storage: the schemas of the **System Model**, the assertion catalog and the **Report** |
| Active vocabulary | What the selected packages declare: each predicate that they read and each predicate that projects into an attribute, the subject types of those predicates, the Capability keys that they read with each parent, the Question Kinds of rule 8, and each other dependency that they declare | Each schema that a model is given, and the checks of the gate |
| Effective facts | The facts that one job establishes | The lanes, the rules and the questions of that job |

**Each schema that a model is given comes from the active vocabulary.** This
covers the assertion pass, the capability reader, the critic and the re-ask.
The one part that does not come from the whole active vocabulary is the
Question Kinds of a critic and its re-ask, which rule 8 sets.
**The gate checks model output against the active vocabulary.** The gate
refuses a row that names a value outside it, also where a vendor drops an enum
from the schema. The gate checks a critic's `UnknownRef.question` against the
Question Kinds that the critic got, by the maintainer's ruling of 2026-12-25.
Those are the kinds of its own package, and `critic.review_issues` checks the
field against them. The stored schemas stay wide, because a stored record is not an
input of a model.

**A job that resumes with another selection checks its rows against its own
selection.** A row outside that selection is set aside and kept, never
deleted. **The same rule applies to the answers that a new job carries from an
earlier job** (ADR 0079), by the maintainer's ruling of 2026-12-25. An answer
outside the selection of the new job is set aside and kept. It reaches no
prompt, no rule and no question of that job.

**The questions of the new job decide which carried answers it takes.** Each
Capability question and each Question Kind comes from a selected package, so this
rule sets aside each answer outside the selection. An attribute question comes
from the prior of a selected package (`question_prior.json`), from its
precondition, or from Sources that disagree (ADR 0163). A **Link Question** comes
from the assertion catalog. Each attribute reaches each package through the
**System Model**, and each present package reads `represented-by`, which a link
answer writes. So neither answer is outside a selection.

**The rule also sets aside an answer that no question of the job asks**, where a
selected package reads the fact. For example, the prior of STRIDE names the
encryption at rest of a data store, and the prior of ASVS does not. So a job that
selects ASVS alone takes that answer only where its Sources disagree about the
encryption. It takes no answer to a Question Kind, because the prior of ASVS
names no kind.

**The parts of an attribute answer stay together or go together.** An answer
with a known value has these parts:

- the value in the **System Model**;
- the entry in `SystemModel.answered`;
- the note on the element;
- the extracted value of the attribute and of the notes, in
  `SystemModel.extracted_values`;
- a row in the assertion catalog, where the attribute has a pair in
  `EQUIVALENT_FACTS`.

A new job that carries answers builds its own model from its own Sources, and it
holds no checkpoint of the earlier job. So a carried answer that it does not take
writes none of these parts. A job that continues or follows up another job keeps
the checkpoint and the selection of that job, so the selection sets no part aside
there. An "I don't know" writes the note and the extracted value of the notes,
and the attribute stays open.

**A Linked Job selects a framework that its parent did not select**, by the
maintainer's rulings of 2026-12-31 (ADR 0054). It starts from the record of its
parent and has the active vocabulary of its own framework. So its lanes and its
critic get what a job that selects the framework at the start gives them for the
same record and the same answers. One case differs. Where a correction to "I don't
know" opens a trust zone again, the Assumption on the zone has the words of code
and not those of extraction. The model that it starts from holds the value
that extraction gave to each attribute, and each statement of the capability
reader on a key that its framework reads. The run writes each answer
again, so no part of an answer that it does not take stays. An answer that states
a Capability that its framework does not read is set aside, and
`JobRecord.carried` of the Linked Job keeps it. The capability reader gets only
the keys that no reader of the assessment was asked for and that the assessment
holds nothing about.

Today:

- A resumed job and an amended job take the selection of the job that they
  continue (`parent.whole_frameworks()` in `job_answers.py`). So no resume and
  no amendment on `main` changes the selection.
- `JobAnswers.add_framework` starts a Linked Job with the framework that the
  owner adds. `AnswerState.linked` gives the answers and `fact_writes.linked_model`
  gives the model that it starts from.
  `tests/test_linked_framework.py::test_a_linked_job_sends_the_requests_of_a_job_that_selects_the_framework`
  holds the equality for each development case.
- A new job can carry the answers of an earlier job (`carried_from` in
  `job_answers.py`), and the new job can have another selection.
  `carried_from` does not compare the packages of the two jobs.
- `AnswerState.carried` gives each carried answer to `links.check_answers`, which
  refuses an answer to a fact that the job does not ask. A refused answer is in
  `Carried.dropped`, with the reason `not-taken` where the element exists and no
  Control writes the fact. It stays in `JobRecord.carried` of the job that waits
  at its pause. `JobRecord.held_answers` gives it to a later job that carries
  from that job. The **Resumed Job** that the answers start holds only the
  answers that the questions took, so a job that carries from the Resumed Job
  does not get it.
- `tests/test_reuse_answers.py::TestAnAnswerOutsideTheSelection` holds this.

**A job that selects two packages keeps the evidence that the two share.**

Today the questions follow this rule: they come from the selected packages
alone (tests 26 and 27). The carried answers follow the questions, the inputs of
the assertion pass and of the capability reader follow the active vocabulary, and
the inputs of the critic and of the re-ask follow rule 8. Rule 10 lists each gap.

### 5. The shared limits stay for the deployment

**The widest fan-out, the deadline waves and the retry capacity stay for the
deployment**, by the maintainer's ruling of 2026-12-25. The reason: they
protect the machine and the rate limits of a vendor, and they change no input
of a model and no finding. Rule 4 does not cover them, because they are not an
input of a model. An installed package can change a shared limit for a job
that does not select it.

Today:

- `frameworks.widest_fan_out` sums the lanes of each package in `PACKAGES`:
  23, from 6 STRIDE lanes and 17 ASVS lanes.
- `batch_calls.job_places` gives each job that many places for its lane calls
  and its batch calls, and `job_deadline.waves` divides the calls of a stage
  by that number.
- `binding._RETRY_CAPACITY` is `budgets.widest_llm_calls`, 309: one retry for
  each call of a job that selects each package. One retry budget serves each
  binding of the process.
- `config/resilience.toml` sizes its bounds against `widest_fan_out`.

So a third package changes the places and the deadline of a job that does not
select it. This rule accepts that.

### 6. A Capability key belongs to no package

A **Capability** is a fact about the application. By the ruling on decision
6, its key has the shape of each other fact. ADR 0180 names the three parts of
a **Fact**: a **Subject**, an original **Predicate** or an attribute of an
**Element**, and a **Scope**. Today `CapabilityKey` is a closed `Literal` of
166 plain keys, and no subject type of `SubjectType` names the whole
application. A registry entry holds what
the key cannot: its parent, where it is a part of another Capability, and its
reviewed wording. A package that needs a Capability that does not exist adds a
key in its code edit.

**A child makes a shared parent present only where the child has evidence and
a package that the job selects reads the child**, by the maintainer's ruling of 2026-12-25. The
record names the child. A package that is installed and not selected
establishes nothing, so a statement of a key outside the active vocabulary
makes no parent present.

**The present form of this rule is a test on the field rows.** Three writers
state a Capability:

- An answer states only a key that a selected package asks.
- The capability reader states only a key that a selected package reads, or a
  parent of one.
- `with_field_capabilities` writes the rows of `FIELD_CAPABILITIES` in each job.
  `tests/test_field_capabilities.py::test_each_package_that_reads_capabilities_reads_each_row`
  holds that each package that reads a Capability reads each of these rows.

So `resolve` has no filter. The filter waits for the first row of
`FIELD_CAPABILITIES` that one of these packages does not read. The test then
fails, and its message names this rule.

The maintainer accepts the consequence. The result of a package that reads
the parent can differ between a job that selects it alone and a joint job.
That difference is information about the application. In experiment 31, a
present child of a third package made its core parent present, and ASVS level
3 went from 47 applicable requirements to 49.

Today:

- `CAPABILITIES` in `katra.capabilities` names no framework, so two packages
  can read one key.
- `capabilities.resolve` fills each unknown key from its links: an absent
  ancestor makes it absent, and a present descendant makes it present. The
  implied fact carries the quotes of the child, and `CapabilityFact.derived_from`
  names the child. Each present statement has a quote or a basis that the gate
  checked (ADR 0085, ADR 0086). `resolve` reads each key of `CAPABILITIES`,
  whatever the selection.
- ASVS reads the key of each of the 18 field rows, and STRIDE reads no key.

### 7. The Evidence Catalog is filtered to the packages that the job selects

A lane can cite an **Assertion** of the assertion catalog where one or more
packages that the job selects read its predicate. An Assertion whose predicate
no selected package reads is not in the **Evidence Catalog** of that job. This amends test 2 of ADR 0010, which
gives each entry to each lane of each framework. The other parts of the
catalog do not change: each unknown or absent attribute and each decided
**Boundary Crossing** stay in it for each lane.

**`main` has no filter today, and it needs none.** With rule 3, each present
package reads each predicate, so no row is outside a selection.
`tests/test_predicate_readers.py::test_each_package_reads_each_predicate_with_no_graph_field`
holds that. It fails on the first predicate that a package does not read.

**The rule is at the gate, and not in the catalog.** `assertions._resolve_row`
drops a row of the assertion pass whose predicate no selected package reads,
before the row enters the assertion catalog. So the set that an agent chose from
and the set that its choice resolves against are one set, because both read that
catalog. On `main` the calls of `evidence.evidence_catalog` are in
`graph.preparation_inputs`, `evidence.prepared_view` and
`graph_api.RecordGraph.evidence`, which `fan_in.fan_in` and the load check of a
Report read.

**One path stays open**, by the maintainer's ruling of 2026-12-28. An answer of
the owner, or a Control, can write a row whose predicate no selected package
reads. For example, a Question Kind has several parts, and a selected package can
read one of them and not another. Such a row states a fact that the owner gave,
and not a fact that a model found.

Two tests hold what a class `unused` must not break:

- `tests/test_rule_informed_by.py::test_a_package_reads_both_sides_of_a_conflict_pair_or_neither`
  holds each pair of `CROSS_CONFLICTS`. Where a package reads one side alone, the
  conflict of the pair is lost.
- `tests/test_framework_neutrality.py::test_a_predicate_that_a_function_of_a_rule_module_names_is_required`
  holds each predicate that a function of a rule module names, such as
  `represented-by`. Without its row, a STRIDE rule loses its lead with no sign.
  `tests/test_predicate_readers.py::test_a_predicate_that_a_rule_reads_is_required`
  holds each predicate of `PREDICATE_READERS`.

The case against, on record: ADR 0010 says that a fact is about the submitted
Sources and not about a method. In a job with one package, the filter hides a
fact that no rule of that package reads, also where a lane could use it. The
class `evidence` of rule 3 keeps such a fact, and only a reviewed `unused`
removes it.

### 8. A critic gets the Question Kinds of its own package

**A critic gets each Question Kind that has a part that its own package
reads**, by the maintainer's ruling of 2026-12-25. This applies to its prompt
and its schema, and to the re-ask. With rule 3, each present package reads a
part of each of the 15 kinds, so each present critic keeps each present kind,
and nothing changes today.

The cost: in a joint job, a critic that needs a fact of a kind that only
another package reads falls back to a free-text subject. The share of
free-text subjects measures that cost. In a framework with **Question Lines**,
the critic asks its Question Line before it writes a free-text subject
(ADR 0047).

Today `frameworks.question_kinds_of` derives the kinds of a package from its
`predicate_classes`. A part that projects into an attribute counts as read,
because each package reads the **System Model**. `RulingBatch.question_kinds`
of the package's rulings holds the result. The prompts of the critic and of
the re-ask, the schema of the rulings and `critic.review_issues` read it. A
critic gets each part of each kind that it gets. The stored `UnknownRef` holds
each kind of `QUESTION_KINDS`. `tests/test_job_vocabulary.py` adds a third
package to a copy of the code, and holds the prompt and the schema of each
present critic and re-ask to those of this tree.

### 9. The instruction digest covers each schema that a model is given

The instruction digest (`graph.instruction_digest`) is one of the seven parts
of an **Execution Identity**, under the key `instructions` in
`identity.execution_identity`. The execution fingerprint
(`identity.execution_fingerprint`) hashes that identity.

**The instruction digest also covers each output schema that a model is
given**, by the maintainer's ruling of 2026-12-25. The reason: an Execution
Identity holds each thing that decided what a node could answer, and a schema
is one of them.

> **Ruling of the maintainer, 2026-12-28.** "do we make a job's fingerprint also
> cover the output format that the model must follow?" Answer: "yes".

The maintainer accepts two costs:

- Each execution fingerprint moves one time. A deployment with **Blessed**
  fingerprints reads `uncertified` until its own sanctioned sweep blesses the new
  ones. That sweep is a paid run. `config/blessed-fingerprints.toml` of this
  repository holds no fingerprint, so this repository needs no sweep.
- A new version of pydantic, which writes the schema, moves each fingerprint where
  the text of a schema changes.

**The digest holds the text of each schema with its keys in the order that a
model gets.** The order of the properties can change what a model writes. Of the
261 pairs of adjacent properties in the schemas of the present selections, 151 can
change places with no change in a text with sorted keys, because one or both of
the two are not in `required`. The order is stable: a build gives the same text in
each process, whatever the hash seed.

**No Baseline identity moves.** The digest is not a part of the identity of a
**Baseline**. `BaselineIdentity` in `evals/harness/baseline.py` holds seven
parts: the repository commit, the corpus digest, the models, the sampling,
the frameworks, the upstream provider of each aggregator tier, and the
upstream pins.

Today the digest covers the composed instruction of each LLM node of the
built graph, the batch size and the batch instructions of a node that runs in
batches, and the row of each active key in the capability table. It also covers
the output schema of each LLM node, as `provider.sent_schema` gives it, and
`diagram_model.DiagramRows`, which the diagram batches of `extract` ask for. Two
schemas stay out:

- The schema of the join (`merge.Assembly.join_schema`) holds the refs of one job.
- The schema of an image reading (`readings.ImageRead`) belongs to a call that is
  not a node of the graph. The digest does not hold the instruction of that call
  either.

These things compare a fingerprint:

- the blessed manifest of a deployment, which `certification.certify` reads
  for the **Certification** of each job and of each sweep that the eval CLI
  checks, and which `evals/harness/certify.py` writes after a sanctioned
  sweep;
- the check of the **Provider Smoke** run (`smoke._fingerprint_mismatches`);
- each eval artifact, whose node runs carry the fingerprint and the inputs
  that compute it again.

### 10. What `main` does today against rule 4

Experiment 31 found a gap on each surface below. A test holds the row on the
parent Capability. A new package states its own rows in its code edit.

| Surface | Today on `main` | After this ADR |
| --- | --- | --- |
| The table of the assertion pass | `prompts.render_predicates` renders the extracted predicates of the active vocabulary, which are each of the 27 for each present selection | No change |
| The enums of the assertion pass | `assertions.proposal_schema` lists the extracted predicates of the active vocabulary, and the types of their subjects, which are each of the 6 for each present selection | No change |
| The table of the capability reader | `extraction_gate.judge_extraction` renders the active Capability keys that no statement answers. A job whose packages read no key gets no table. For a Linked Job, `graph` renders only the keys of `Resumption.unread` | No change |
| The enum of the capability reader | `capability_reader.reading_schema` lists the active Capability keys, which are each of the 166 for a job that selects ASVS | No change |
| The prompts and the schemas of the critic and of the re-ask | The kinds of the critic's package (rule 8), which are each of the 15 kinds for each present package | No change |
| The instruction digest | `graph.instruction_digest` expands the capability table with the active Capability keys, and holds each output schema of a node (rule 9) | No change |
| The checks of the gate | `assertions._resolve_row` checks a row of the assertion pass against the active vocabulary (`unknown-predicate`), and `assertions.parse_predicate` checks a stored row against the whole `REGISTRY`; the re-ask check of `capability_reader.reading_schema` and `capability_reader.with_stated_capabilities`, which drops such a row, check a key against the active Capability keys; `validation.py` checks a statement of the model against the whole `CAPABILITIES`, because `with_field_capabilities` writes statements in each job, also where no selected package reads a key; `critic.review_issues` checks `UnknownRef.question` against the kinds of the critic's package | No change |
| The resolution of a parent Capability | `capabilities.resolve` reads each key of `CAPABILITIES`, and a test holds the field rows (rule 6) | The active Capability keys, from the first field row that a package that reads Capabilities does not read |
| The readers of a predicate | `frameworks.validate_package` refuses a `predicate_classes` table that omits a predicate of `unprojected_predicates()`, so a predicate that a code edit adds forces an edit to each other package. `frameworks.readers_of_predicates` derives the readers from the classes | A class for each predicate (rule 3) |
| The rows that the service needs before a job can select a package | `early_questions.QUESTION_PRIOR` from `question_prior.json`, and `VERSION_FOR` and `IDENTIFIER_OF` in `evals/harness/fingerprint.py`, each keyed by `FrameworkName` | A package states each such row in its code edit |
| The Evidence Catalog | No package filter (ADR 0010), and each package reads each predicate | No change: the gate keeps a row of a model out (rule 7) |
| The shared limits | `widest_fan_out` and `widest_llm_calls` read each package | No change (rule 5) |

## The tests that a third package meets

These tests hold a shared table to the packages together, and not to one package:

- `tests/test_asvs_applicability.py::test_every_capability_has_a_package_that_reads_it`
  and `test_every_capability_that_a_package_declares_is_in_the_table` hold rule 6.
  Each key of `CAPABILITIES` has one or more readers in `PACKAGES`, with the
  parent rule, and each key that a package declares is in `CAPABILITIES`.
- `tests/test_rule_informed_by.py::test_every_part_informs_a_rule_of_a_package`
  holds that each part of each Question Kind is in the `informed_by` of a rule of
  one or more packages. A kind that only one package reads passes it.

These tests of `tests/test_predicate_readers.py` state the reads of the present
packages, so the author of a third package edits them in the same code edit:

- `test_the_class_counts_of_each_package`;
- `test_each_package_reads_each_predicate_with_no_graph_field`, on the first class
  `unused`;
- `test_a_package_whose_rules_read_capabilities_reads_each_key`, which has a row for
  each package.

## Considered options

- **A `NoRule` reason counts as a read, as in ADR 0042.** Rejected: the
  reason says why no rule fires, and not whether a lane needs the fact, so the
  filter and the vocabulary isolate nothing.
- **Only a rule ID counts as a read.** Rejected: STRIDE then reads 10 of the
  48 unprojected predicates and ASVS reads none, so a lane loses rows that
  only a lane uses.
- **A predicate that only ranks questions is `evidence`.** Rejected: code
  uses it, so `evidence` then has two meanings.
- **Classify each present predicate from the code alone.** Rejected: the code
  shows what a rule reads, and not what a lane needs.
- **The gate checks against the installed vocabulary, and the filter removes
  the extra rows.** Rejected: a row of an unselected package then enters the
  record of the job.
- **Schemas stay out of the fingerprint.** Rejected: a schema edit then gives
  a node another answer under the same fingerprint.
- **A new eighth part of the Execution Identity for schemas.** Rejected: it
  moves each fingerprint as the digest does, and also gives each stored
  identity of the old version another shape.
- **A parent made present by another package's child is a leak.** Rejected:
  a Capability is a fact about the application, and two packages in one job
  could then read it in two states.
- **The shared limits follow the selection.** Rejected: each present job of
  one package then changes its places and its deadline now, and one retry
  budget for the process cannot follow one job.
- **A critic gets the Question Kinds of the job.** Rejected: the instruction
  of a critic then depends on the other packages of the job.
- **The Evidence Catalog is filtered to the package of the lane.** Rejected:
  a joint job then loses the evidence that its packages share.

## Consequences

- The present output of each job stays as it is. "The state of each rule" says
  which rules hold now.
- A change of an output schema moves each execution fingerprint (rule 9). A
  deployment with Blessed fingerprints then needs its own sanctioned sweep. No
  Baseline identity moves.
- ADR 0010 keeps its three tests for a new part of the catalog. Where no selected
  package reads a predicate, its second test does not give an Assertion of that
  predicate to a lane.
- Through a parent Capability, a third package can make the result of
  another package in a joint job differ from its result alone (rule 6).
- A third package can change the time limits of a job that does not select it
  (rule 5).
- A new package states, in its one code edit, each row that the service needs
  before a job can select it.
- A package that reads a key that does not exist adds the key to
  `CAPABILITIES` in its code edit, and the key belongs to no package.
