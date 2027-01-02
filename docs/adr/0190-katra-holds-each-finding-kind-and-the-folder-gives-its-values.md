# 190. katra holds each finding kind, and the folder gives its values

- **Status**: accepted
- **Date**: 2027-01-02
- **Effort**: [#473](https://github.com/mstarks01/katra/issues/473)
- **Amends**: [ADR 0188](0188-a-folder-of-data-describes-a-framework.md), section 2: a
  record of the kind `threat` gets its lanes from the folder, and no code of one
  framework holds it
- **Evidence**: the comparison in the pull request. Each answer schema, each of the 569
  requests of the corpus, and each stored shape that loads is equal before and after

## Context

The maintainer ruled that a framework becomes data, with little or no new code for a new
framework. A second ruling says that each framework folder is malicious, and that katra
uses allow lists. After ADR 0188, STRIDE still had its own Python: the record of a
threat. Almost all of that code is true for each method that finds threats.

## Decision

### 1. `framework.toml` names a kind

`kind` is `threat` or `requirement`. A **Finding Kind** is code of katra, and a folder
adds none.

| Kind | What a finding is | Where the code is |
| --- | --- | --- |
| `threat` | An attack that an action makes at a place | `katra.frameworks.threat` |
| `requirement` | A requirement of a catalog that applies to the system | `katra.frameworks.asvs`, for the one framework of this kind |

### 2. What a threat framework gives, and what katra keeps

| Part | Who has it |
| --- | --- |
| The categories of a threat, which are the lanes | The folder, in `[lanes]` |
| The lanes that each verb may be filed in | The folder, in `[lanes_of_verb]` |
| The verbs, the attacker positions, and the position that a verb fixes | katra |
| The severity matrix, the confidence of a conditional threat, the rank | katra |
| The claim ID, and its limit of 99 threats in a lane | katra |
| The checks of a proposal, the block, its summary and its marks | katra |

### 3. The types come from the folder when it loads

`threat_framework` makes the record, the ruled record and the block. Each one is the
class of the kind with the lanes as a closed set. So a record refuses a category of
another framework.

A name of a class and its docstring are in a JSON schema, so a made class keeps the
docstring of its base. The block and its summary take the name of the framework, and
the docstring of the block names that summary. The answer schemas of a model hold no category, because the
service knows the lane of each agent.

The type checker reads a category as text. The set is closed at run time: in the folder
check, in the record, and in the eval records through
`evals.harness.identity.StrideCategory`, which reads the same lanes.

### 4. The values are untrusted

`[lanes_of_verb]` names each verb of `katra.actions` one time, and no other verb. Each
row names one lane or more of the same folder, and no lane two times. Each lane takes one
verb or more, because a lane with no verb rejects each of its threats. The name of a
lane has 32 characters or fewer, because a row of a Control and the reason of a
rejection hold it.

## Considered options

| Option | Result |
| --- | --- |
| The lanes of STRIDE stay a `Literal` in Python, and a test compares them with the folder | Refused: a second threat framework then needs code |
| `category` is plain text in the record | Refused: a stored report could hold a category that no framework has |
| The verbs in the folder | Refused: the identity of a claim and the prompts read them |

## Consequences

- A second threat framework needs a folder, a name in `FrameworkName` and a row in the
  registry. It also needs its row in `config/frameworks.toml`, its words in
  `webapp/review.py` and its tables in the evals. It gets its record types from the
  folder.
- **The answer schemas of the kind name STRIDE in their descriptions.** A model of a
  second threat framework would read that name. A neutral text changes a request of
  STRIDE, so it waits for that framework.
