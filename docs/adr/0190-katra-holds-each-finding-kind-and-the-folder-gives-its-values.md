# 190. katra holds each finding kind, and the folder gives its values

- **Status**: accepted
- **Date**: 2027-01-02
- **Effort**: [#473](https://github.com/mstarks01/katra/issues/473)
- **Amends**: [ADR 0188](0188-a-folder-of-data-describes-a-framework.md), section 2: a
  record gets its lanes from the folder, and no code of one framework holds it
- **Evidence**: the comparison in the pull request. Each answer schema, each of the 569
  requests of the corpus, and each stored shape that loads is equal before and after

## Context

The maintainer ruled that a framework becomes data, with little or no new code for a new
framework. A second ruling says that each framework folder is malicious, and that katra
uses allow lists. ADR 0188 left the claim record of each framework in Python. Almost all
of that code is true for each method that finds threats, or for each standard with a
catalog of requirements.

## Decision

### 1. `framework.toml` names a kind

`kind` is `threat` or `requirement`. A **Finding Kind** is code of katra, and a folder
adds none.

| Kind | What a finding is | Where the code is |
| --- | --- | --- |
| `threat` | An attack that an action makes at a place | `katra.frameworks.threat` |
| `requirement` | A requirement of a catalog that applies to the system | `katra.frameworks.requirement` |

### 2. What a threat framework gives, and what katra keeps

| Part | Who has it |
| --- | --- |
| The categories of a threat, which are the lanes | The folder, in `[lanes]` |
| The lanes that each verb may be filed in | The folder, in `[lanes_of_verb]` |
| The verbs, the attacker positions, and the position that a verb fixes | katra |
| The severity matrix, the confidence of a conditional threat, the rank | katra |
| The claim ID, and its limit of 99 threats in a lane | katra |
| The checks of a proposal, the block, its summary and its marks | katra |

### 3. What a requirement framework gives, and what katra keeps

| Part | Who has it |
| --- | --- |
| The chapters, which are the lanes, and the requirements with their levels | The folder, in `catalog.json` |
| The rule that says whether each requirement applies, and its question line | The folder, in `applicability.json` and `questions.json` |
| The start condition | The folder, in `lead_rules/rules.rego` |
| The requirements that ask for a document | The folder, in `documents` of `[catalog]` |
| What a requirement with the rule `always` applies to | The folder, in `subject` of `[catalog]`. Another standard is for another type of system |
| Three cumulative levels, with level 1 first, and the level as the option of a job | katra |
| The claim ID: `v`, the version, and the number of the requirement | katra |
| The gap, the question and the exclusion, and the kind of evidence that settles a question | katra |
| The rule that a claim reports no pass, and the rule that silence confirms nothing | katra |
| The checks of a proposal, the block, its scope and its summary | katra |

`Catalog.requirement_of` is the one reader of a claim ID, and it takes the version of its
own catalog. The hook `unit_of` of the record uses it. The rank reads the band of that
unit with `unit_band`.

### 4. The types come from the folder when it loads

`threat_framework` and `requirement_framework` make the record, the ruled record and the
block. Each one is the class of the kind with the lanes as a closed set. So a record
refuses a lane of another framework. The record and the block of a requirement framework
also hold the catalog of their folder, so two standards in one process read nothing of
each other.

A name of a class and its docstring are in a JSON schema, so a made class keeps the
docstring of its base. The block and its summary take the name of the framework, and
the docstring of the block of a threat names that summary. The answer schemas of a model
hold no lane, because the service knows the lane of each agent.

The type checker reads a lane as text. The set is closed at run time: in the folder
check, in the record, and in the eval records through
`StrideCategory` and `AsvsChapter` of `evals.harness.identity`, which read the same
lanes.

### 5. The values are untrusted

`[lanes_of_verb]` names each verb of `katra.actions` one time, and no other verb. Each
row names one lane or more of the same folder, and no lane two times. Each lane takes one
verb or more, because a lane with no verb rejects each of its threats. The name of a
lane has 32 characters or fewer, because a row of a Control and the reason of a
rejection hold it.

`subject` is one printable line of 80 characters or fewer. It goes to the reason of an
applicability entry, as the rationale of each row does.

## Considered options

| Option | Result |
| --- | --- |
| The lanes stay a `Literal` in Python, and a check compares them with the folder | Refused: a second framework of a kind then needs code |
| A catalog as a constant of a module | Refused: a second standard would read the catalog of the first one |
| `category` is plain text in the record | Refused: a stored report could hold a category that no framework has |
| The verbs in the folder | Refused: the identity of a claim and the prompts read them |

## Consequences

- A second framework of a kind needs a folder, a name in `FrameworkName` and a row in the
  registry. It also needs its row in `config/frameworks.toml`, its words in
  `webapp/review.py` and its tables in the evals. It gets its record types from the
  folder.
- **The answer schemas name STRIDE or ASVS in their descriptions**, and two of them name
  a constant that has no module. A model of a second framework of the kind would read
  those names. A neutral text changes a request, so it waits for that framework.
