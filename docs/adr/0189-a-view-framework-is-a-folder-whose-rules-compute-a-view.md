# 189. A View Framework is a folder whose rules compute a view

- **Status**: accepted
- **Date**: 2027-01-02
- **Effort**: [#473](https://github.com/mstarks01/katra/issues/473)
- **Amends**: [ADR 0188](0188-a-folder-of-data-describes-a-framework.md): a folder of
  `frameworks/` can also describe a **View Framework**, which has no Python and no
  model;
  [ADR 0187](0187-the-rules-of-a-framework-are-data-in-rego-and-a-rule-folder-is-untrusted.md):
  the input document also holds the credentials, and the engine also runs the rules of
  a View Framework;
  [ADR 0148](0148-a-framework-is-open-to-every-account-until-an-administrator-restricts-it.md):
  a **Framework Restriction** also says who can see the view of a View Framework
- **Evidence**: `tests/test_view_frameworks.py`, which compares each state with a second
  reader in plain Python, on the recorded corpus and on 1,000 random graphs

## Context

The maintainer ruled that a framework becomes data with little or no new code, and that
an assessment gets **Framework View**s. The maintainer also ruled that each framework
folder is malicious, and that a view shows only what code computes. A company standard
is a framework of its own.

## Decision

### 1. One folder and one name

`frameworks/<name>/` holds two files, and `VIEW_NAMES` of `katra.view_frameworks` holds
the name. A new standard needs no other edit.

| File | What it holds |
| --- | --- |
| `framework.toml` | The name, the version, the categories, the levels and the requirements. A requirement names the kinds of its subject, or says in `not_checked` why no rule checks it. `reads` names each fact of the catalog that its rule reads, and `limit` says what the rule cannot see. `level` says what katra makes of the list, and a file with none has the level `view` |
| `rules.rego` | For each requirement with a subject: the subjects that it applies to, and what the rule finds of each one |

**The level of a folder gives it nothing.** `framework.toml` can also state the level
`model-findings`, with a `judge` table for each requirement that a model judges. A name
in `VIEW_NAMES` loads only with the level `view`, so a folder cannot give itself a model
call. katra runs no folder of the other level.

`VIEW_NAMES` is apart from `FrameworkName`. That type is part of the schema of a job, of
a stored report and of the configuration of a model, and a View Framework is in none of
them. So no job, no tier and no `/v1` request can name one.

### 2. What a rule says

A rule gives a subject one of three states with the facts that it rests on, or no entry.

| State of a rule | What the page says |
| --- | --- |
| `problem` | Problem found |
| `review` | For a person to decide |
| `missing` | "Not read yet" where no reader was asked for the fact. Else "Not decided" |
| no entry | "No problem found". It is "Not read yet" where no reader was asked for a fact in `reads` |

- No text says that the system meets a requirement. A rule reads only what the sources
  state.
- Where a rule gives more than one entry for a subject, the strongest state counts, with
  the facts of each entry of that state. The weaker entries and their facts drop.
- A requirement has the strongest state of its subjects. It also names each fact of
  `reads` that no reader was asked for, whatever its state is.
- The document gives no environment of a fact. A rule that needs two facts together
  gives `review`, and the page shows the environment of each fact.

### 3. The page computes the view

The report page computes the view each time, as it does for each other Framework View.
No job, no reading, no model and no stored value exist for it. An export holds no view.

### 4. An administrator turns it on

The list of carried frameworks holds both kinds, and the shipped list names no View
Framework. The list needs one framework that a job can select. The Frameworks page shows
each View Framework with the same switch and the same restriction.

### 5. The folder is untrusted

| Part | What katra accepts |
| --- | --- |
| Files | The two files, with no link and no pipe. 256 KiB for each one |
| Schema | A closed schema for `framework.toml` and for the answer. 500 requirements, 50 categories and 10 levels |
| The level of the folder | `view`. katra refuses the folder of a View Framework with the level `model-findings` |
| Names and texts | The ID, the category and the level have a closed pattern. Each text is one line that the free-text rule admits, and the page draws it as text |
| The name on the page | 40 characters, and not the name of another framework. A difference of case, of space or of font is no difference. Letters of another alphabet pass |
| Rules | The allow list of the rule engine (ADR 0187) |
| The input | Only the facts that a requirement names in `reads` |
| The answer | IDs and no text. Each subject is of the kind that the requirement names, and each fact is one that the graph holds. katra writes the words. 1,000 subjects of a requirement, and 20,000 facts of a view |
| Time | 5 seconds and 4 MiB of answer |

A fact that a rule names as missing is one that the graph does not hold.

A fault stops that one view. The report page says that the service could not compute the
view, and the log gives the reason.

**A folder that does not load does not stop the start.** The log and the Frameworks page
give the reason. The gate of a **Framework Package** stops the start, because a job would
run on it. No job and no other framework reads a View Framework, so a bad folder must not
stop them.

The web app loads each folder one time, at its start, and keeps the result. So no page
waits for a folder that fails. A folder that fails because the machine is slow stays off
until the service starts again.

## Considered options

| Option | Result |
| --- | --- |
| Add the name to `FrameworkName` | Refused: the schema of a job, of a report and of the tiers would change |
| Use the catalog format of ADR 0188 | Refused: it describes one published catalog with three grains, and needs question lines and applicability |
| The rules give the words of a fact | Refused: the folder could then write a false fact on the page |
| The start stops for a bad folder | Refused: one standard would stop each job |

## Consequences

- A rule can be wrong, or its author can hide a problem. katra shows the facts of each
  state but the last one, and the limit that the author states.
- A standard that needs a fact outside the catalog says `not_checked`.
- A View Framework makes no finding. A finding needs a model or a stored record.
