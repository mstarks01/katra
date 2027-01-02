# 187. The rules of a framework are data in Rego, and a rule folder is untrusted

- **Status**: accepted
- **Date**: 2027-01-01
- **Effort**: [#473](https://github.com/mstarks01/katra/issues/473)
- **Amends**: [ADR 0182](0182-a-package-enters-by-a-code-edit-and-a-job-shows-a-model-only-what-it-selects.md),
  rule 1, under which each part of a **Framework Package** is a code edit: the
  condition and the texts of a **Candidate** rule are data;
  [ADR 0034](0034-an-assertion-is-a-scoped-fact-with-a-support-span.md), whose
  section on the joins of a rule names a table of Python functions: a rule gives
  its joins as data, and one function joins them
- **Relates to**: [ADR 0179](0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md),
  whose typed graph is the source of the input document;
  [ADR 0165](0165-the-diagram-reader-runs-under-a-seccomp-filter-and-the-node-permission-model.md),
  whose launcher runs the engine;
  [ADR 0167](0167-the-app-builds-the-image-decoder-at-its-start.md), whose build
  also builds the engine
- **Amended by**: [ADR 0189](0189-a-view-framework-is-a-folder-whose-rules-compute-a-view.md):
  the input also holds the credentials, and the engine also runs the rules of a
  **View Framework**
- **Evidence**: the comments on #473, and
  `tests/fixtures/stride-rule-parity.json`, whose digests did not change

## Context

The maintainer ruled on 2027-01-01 that katra runs rules in Rego, with the leanest
integration, and that the parts of STRIDE and ASVS that can move, move. A second
ruling of that day says that each framework folder in the new format is malicious,
also the folders of STRIDE and ASVS. katra states what a folder may hold and do,
and refuses all else.

## Decision

### 1. The format

> **Amended by [ADR 0188](0188-a-folder-of-data-describes-a-framework.md).** The rule
> folder is `frameworks/<name>/lead_rules/`, and the folder above it holds the other
> data files of the framework.

A rule folder is `lead_rules/` in the folder of the package. It holds two files:

- `rules.rego` holds the condition of each rule and of the **Precondition**. Its
  package is `katra.<framework>`, and its `answer` holds the leads of each rule and
  the answer of the precondition.
- `rules.toml` holds the lane, the question, the effect, the predicates and the terms
  of each rule, and the names of the facts that it gives. It also says who decides the
  precondition.

`katra.rego_rules.load_rules` reads a folder and gives the same `Rule` values and
the same two functions as a package in Python. So no reader of a rule or of a
precondition changes. The rules and the preconditions of STRIDE and ASVS are in this
format.

**A rule never searches a text.** A rule in `rules.toml` can list literal terms and
the attributes where katra looks for them. katra finds them with the one matcher of
the service, `matches_term`. The document gives each hit: the element, the attribute,
its text and the term. The rule in Rego reads the hits. So Rego has no second matcher,
and the engine has no function for a regular expression. In ASVS, one general rule gives
the leads of each rule on terms.

**The precondition has two forms.** `precondition = "always"` says that each valid model
satisfies the framework, and the engine does not run to answer it. A `[precondition]`
table says that `rules.rego` decides, and it can list terms. The answer is `satisfied`,
`refuted` or `undecidable`, with the attributes that can decide it. ADR 0027 and ADR 0135
hold: in ASVS, a term can satisfy and never refute.

### 2. The input

`katra.rule_input` writes one neutral document from the typed graph. The document
holds the elements, the flows, the crossings, the through paths, the settled facts
and the hits of the terms. It names no framework.

A rule does not compare scopes. It names the facts that a lead rests on, by their
places in the document, and Python joins them with `join_scopes`. So ADR 0034 has
one reader.

### 3. The engine

The engine is the program of `rule_engine/`, on Regorus 0.15.0 with its `std`
feature only. Regorus compiles no function for HTTP, for the clock or for the
environment in that build. The program runs once for each framework and each graph,
and the result stays with the graph object.

OPA is a tool of CI only. It checks the types of each rule against the schema of
the input document. `tests/rego_check.py` then refuses a comparison that can never
be true, such as a comparison of a flow ID with an element ID. Both are an aid for
the author of a rule, and no protection of the service.

### 4. A rule folder is untrusted

These checks run each time katra loads or runs a folder:

| Part | What katra accepts |
| --- | --- |
| Files | The two names, as regular files of 64 KiB at most, in a folder that is no link |
| `rules.toml` | A closed schema. Each name is a slug. Each text is one line that the free-text rule admits (`katra.free_text`), so it holds no control character, no direction mark, no zero-width character and no address. A term is such a text too, in lower case, with 40 characters at most and a `$` only at its end. A folder holds 400 terms and 3,000 characters of them at most. A rule names each attribute to search one time |
| `rules.rego` | The parts of Rego and the five functions that `rule_engine/src/allow.rs` lists. The program checks the parsed tree before the evaluation. No import is on the list |
| The run | One process for each framework, with the input document on stdin, an empty environment, 30 s, 256 MiB and 16 MiB of output |
| The answer | A closed schema: the rules that `rules.toml` declares, elements and facts of the document, and 150 leads for each rule at most. A text is one of the document or one that `rules.toml` declares. The answer of a precondition is one of three words, and each of its facts is an attribute that its element has |

More than 150 leads for one rule is a fault, and katra cuts none. A rule can cut its
own list: each through-path rule of STRIDE gives the first 150 paths of a model.

Two limits bound the work of Python for the leads of one graph. Their texts read 5
million facts at most, and a folder at that limit takes 2 to 5 s. They hold 20
million characters at most. A join has three steps at most. More is a fault.

The search for the terms reads the text of the whole model for each term. A folder at
the limit takes 7 s on the worst model that the service admits, and ASVS takes less than
1 s. The worst answer of ASVS has 9.4 MB, because 26 rules can each show 600 characters
of each element.

The log holds the text of a fault, so a fault quotes no text of the model. The
program gives the place of an evaluation error in `rules.rego`, and not its text.

A question and a fact reach a lane agent as a value of the session state. No text of
a folder goes into an instruction template.

### 5. Each fault stops the work

An engine that is not built, an engine that fails, a limit and an answer outside its
schema each raise `RuleFault`. No fault reads as "no leads" or as an answer of the
precondition. The package gate runs
each rule on an empty graph, so a service with no engine does not start. The fault
names its framework. It does not change the leads of another framework.

### 6. The sandbox

The engine runs under the launcher of `katra.sandbox`, with the allow filter of the
image decoder and one more call, `clock_gettime`. glibc reads the clock at the start of
about one process in 38,000, in a loop that does not end where the filter refuses the
call. The engine is a static program, so it opens no file at its start, and the
filter refuses each open of a file, each socket and each new process.

The filter cannot refuse one call: `execveat` with an absolute path. So code that
takes control of the engine can run another program in its place. That program stays
under the same filter, with no file and no socket, so the engine puts on no second
filter.

The container image builds the engine with musl libc, whose licence is MIT. A build
on another Linux host links the glibc of that host, and katra does not ship that
program.

The filter needs x86_64 Linux. On another host, the engine runs as a plain process,
and the service logs one warning at its start. The first evaluation decides this
once. Where the host has the filter, a later fault of the filter is a fault of the
engine.

The two protections have different tasks:

- The list of the language protects against a hostile folder, on each host.
- The sandbox protects against a fault in the engine or a hostile crate, on a host
  that has one.

### 7. The build

The engine needs Rust on each install from the source, because each analysis needs
the rules. The app builds it at each start, as it builds the image decoder. Each
other install runs `python -m katra.build_rule_engine`. Cargo takes the locked
crates and checks each hash. A build gets the variables that it needs and no other
variable, so the code of a crate finds no API key in its environment.

## Considered options

| Option | Result |
| --- | --- |
| OPA in the service | A program of 62 MB for the same leads. It compiles the HTTP functions in. |
| `regopy` | Refused: it writes a quotation mark as broken JSON. |
| A Python extension of Regorus | Refused: a fault of the engine is then a fault in the process that holds the credentials. |
| A plain process with no sandbox | 2.3 ms in place of 26 ms for each evaluation. Refused, because the evaluation runs once for each graph, and a request of the web app ran it one time at most. |
| A list of refused functions | Refused by the ruling: a new function of the engine would pass. |

## Consequences

- No lead and no answer of a precondition changes, so the version of the Candidate
  rules does not change.
- A rule needs no Python. A new rule is a row of `rules.toml` and a condition.
- An install from the source needs Rust and a C linker for each analysis.
- **A folder can hide or invent leads of its own framework.** No check can prove that
  a rule is honest.
- **A folder gives text to a model.** No list can tell if a sentence is honest.
- A folder holds no Python. The code of each **Finding Kind** is in katra
  ([ADR 0190](0190-katra-holds-each-finding-kind-and-the-folder-gives-its-values.md)).
- A build script of a hostile crate runs with the rights of the user who builds. The
  closed environment hides the API keys of the process from it, and it does not hide
  the files of that user.
- The engine refuses each part of Rego that no rule uses, such as `not` and `every`.
  A rule that needs one adds it to `allow.rs` and to its test.
