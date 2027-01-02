# 188. A folder of data describes a framework

- **Status**: accepted
- **Date**: 2027-01-02
- **Effort**: [#473](https://github.com/mstarks01/katra/issues/473)
- **Amends**: [ADR 0187](0187-the-rules-of-a-framework-are-data-in-rego-and-a-rule-folder-is-untrusted.md):
  a rule folder is `frameworks/<name>/lead_rules/`, and its checks also cover the
  other data files;
  [ADR 0182](0182-a-package-enters-by-a-code-edit-and-a-job-shows-a-model-only-what-it-selects.md),
  rule 1 and rule 3: the description of a **Framework Package** is data, and the
  class `required` comes from the rules;
  [ADR 0042](0042-every-predicate-states-its-reader.md): no field names the rule that
  reads a predicate, because `rules.rego` names the predicate
- **Amended by**: [ADR 0189](0189-a-view-framework-is-a-folder-whose-rules-compute-a-view.md):
  a folder can also describe a **View Framework**, which has two files of its own;
  [ADR 0190](0190-katra-holds-each-finding-kind-and-the-folder-gives-its-values.md):
  the folder names a **Finding Kind**, and a threat gets its lanes from the folder
- **Evidence**: the comparison in the pull request. Each member of each package, and
  each of the 569 requests of the corpus, is equal before and after the move

## Context

The maintainer ruled on 2027-01-01 that a framework becomes data, with little or no
new code for a new framework. A second ruling says that each framework folder is
malicious, also the folders of STRIDE and ASVS, and that katra uses allow lists and
no filters.

## Decision

### 1. One folder holds the framework

`frameworks/<name>/` holds the Markdown texts and these data files:

| File | What it holds |
| --- | --- |
| `framework.toml` | The **Finding Kind** and its values (ADR 0190), the names, the version, the licence, the lanes with their prefixes and element types, the batch sizes, the version of the Candidate rules, the lines of the reading editor, the predicates that no rule reads, and the rules that select each **Reference Note** and **Worked Case** |
| `lead_rules/` | The **Candidate** rules and the **Precondition** (ADR 0187) |
| `catalog.json`, `applicability.json`, `questions.json` | The catalog of a framework that publishes one: its requirements, the rule that says whether each one applies, and its **Question Line** |

A comment in `framework.toml` holds the evidence for a value, beside the value.

`katra.frameworks.folder` reads the folder and makes the `FrameworkPackage`. It names
no framework. So no reader of a package changes.

### 2. What stays in Python, and why

| Part | Reason |
| --- | --- |
| The claim record, the answer schemas and the report shapes | A model fills them and a report stores them. They are the kind of a finding, and not the description of one framework |
| The closed set of the lanes in the record of ASVS | The stored schema spells it. The package does not load where it differs from the folder |
| The template of a claim ID | It is the format of a stored ID. A template is also a small program, so the folder gives only the version and the prefixes |
| The bands and the rank | They read the record |
| The unit that a claim is about | It reads the record |
| The options of a job | They are the request schema |
| `question_prior.json` | katra measured it over its runs. It is no claim of the framework |
| The headings of the review page | They ask about the kind of the finding |

### 3. The read class of a predicate

katra reads `rules.rego` and the `informed_by` of `rules.toml` for the names of
predicates, and no comment. Each one that they name is `required`. `framework.toml`
lists each other one as `evidence` or `unused`. The gate refuses a predicate with no
class or with two.

A rule can also reach a predicate with no name in quotation marks: `facts[e].destination`,
or a loop over all predicates. katra does not find that read, so the author lists the
predicate. A wrong class changes only what the framework itself gets.

### 4. The folder is untrusted

| Part | What katra accepts |
| --- | --- |
| Files | The names in `DATA_FILES` and the Markdown files that the package declares. The gate refuses each other file, and each data file that is a link or a pipe. A Markdown file can be a link to another text of the same folder. A folder with no `[catalog]` holds no file of a catalog |
| Where | katra reads the data files of the install only. `KATRA_FRAMEWORKS_DIR` can name another root for the Markdown texts. A data file in that root must be equal to the file of the install, and the gate refuses another one |
| Size | 64 KiB for a rule file and 256 KiB for each other one. 20 lanes, 1,000 requirements, 100 notes, 100 cases and 100 rules for each one. A batch has 5 to 200 drafts or targets |
| Schema | A closed schema for each file. A field that it does not name and a key that is there two times are faults. A value of another type is a fault in `framework.toml` and in the files of a catalog |
| Names | A lane, a note and a case is a slug, so it is no path. A version holds letters, digits and dots, so it adds nothing to the ID template. A prefix holds one to three capital letters |
| Texts | One line that the free-text rule admits. The text of a requirement and the credit can hold an address, so for them only the character rule applies |
| Applicability | An expression over the registered **Capabilities**, with the operators of `katra.capabilities`, in 500 characters |
| The catalog | Three files that agree: one version, one set of requirements, and each ID in its chapter and section. `framework.toml` gives the SHA-256 of `catalog.json` |

The SHA-256 protects against an edit by accident, and not against a hostile folder,
because the folder holds both.

## Considered options

| Option | Result |
| --- | --- |
| The data files stay beside the Python of the package | Refused: a framework with no Python has no such folder, and two roots describe one framework |
| A data file of `KATRA_FRAMEWORKS_DIR` replaces the file of the install | Refused: the lanes and the IDs of stored reports come from it, and a wrong root would change them with no sign |
| The ID template in the folder | Refused: `str.format` reads attributes of its arguments |

## Consequences

- No request, schema, stored shape, ID or lead changes.
- The IDs of a catalog have the form `V1.2.3`, with three grains and the levels 1 to 3.
  A standard with other IDs or other grains needs a change of `folder.py`.
- **A folder gives text to a model and to a page.** No list can tell if a sentence is
  honest.
- **A folder can lower its own cost limits or raise them**, inside the limits of this
  record.
