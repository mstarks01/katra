# One rule, one reader

The first defect class in `docs/agents/code-review.md`, with its corollaries.

When two pieces of code answer the same question, they will eventually answer it
differently, and the disagreement is invisible because each one's test agrees
with it. **Give a rule one reader and let every other site call it.**

Where a second reader is unavoidable — an app and an offline gate, a harness
check and a corpus lint — test the two **against each other**, never each
against its own expectation.

**A fix that makes one reader adds the lint that refuses a second reader, in
the same pull request.** `tests/test_one_reader_lints.py` holds the form: an
AST walk that names each site that applies the rule. See "Add the lint that
refuses a second reader" in `docs/agents/code-review.md`.

**List the code that applies the rule, not each place that names its input.** A
site that only defines a constant or logs it cannot apply the rule, and a list
with such sites needs an edit for each rename.

- Match the operation that applies the rule, such as the decode of a value or the
  compare with a bound. `test_the_brand_has_one_reader` lists each function that
  decodes base64.
- Leave out a form only where it can never apply the rule. A copy into a local
  name or into a message can, so keep it in the match. `_apart_from` leaves out
  one node, not each node of a function.
- Identify the one reader by its file, not only by its name.
- Where no narrower match is as strong, keep the site in the list and give the
  reason.
- Match each spelling of a key with `_names_the_key`, and each read at a key with
  `_reads_the_key`.
- Prove each change of a guard. Plant a second reader at a new site, in each
  function that leaves the list, and in each spelling that the guard on `main`
  finds. Drop the change if it misses a plant that the guard on `main` finds.

Examples of one question with two readers, each tested separately: what an
UNREVIEWED key is (substring vs `ast`); whether a finding is answered
(`queue.build_queue` vs `Session.remaining`); which UNREVIEWED table is the table
(first assignment vs last); which version keys a ledger row (`__post_init__` vs
`rekey` vs `VERSION_FOR`); what a filled reading document is (two copies of one
line); when an element ID is checked (the rule and the deriver, on the
empty-slug case).

Five corollaries:

- **A self-sized fence is safe only while its neighbours are fenced too.** Ask
  what sits beside the value, not only what wraps it.
- **A bound that predicts a cost from its inputs is wrong whenever the cost
  turns on which inputs survive a filter.** Count a budget where the work
  happens.
- **A rule that re-derives a value must compare it against the material it
  derives from, never against a value something else derived earlier.** The two
  are readers of one rule separated by *time* rather than by place, so they
  agree until the rule moves and there is no site to read side by side.
  Examples from the alignment and the archive (#1041): an element alias
  re-slugged today against an **Element ID** slugged when the run wrote it; a
  flow alias against a label baked into a flow ID; a signed reference's subject
  ID against an archived catalog's. A mismatch breaks a ruling that is still
  right about the words.

  The repair is one of three, in this order. Derive both sides from the
  authoritative material now — a **name** is authoritative and an ID follows,
  which is what `normalize_element_ids` already states. Where one side is
  frozen, store the components beside the derived key, as a `Vote` stores
  `components` beside `fingerprint`, so a rule change re-keys by recomputation.
  Where neither is possible, version the rule and keep every version's decoder,
  as `FLOW_ID_RULES` does.

  **Before changing any slug, identity or digest rule, replay the archive
  first.** `run.py replay` over `evals/emissions/` costs nothing, and the diff
  is the only thing that says whether a rule change moved a figure. A fixture
  that sets an ID without its name hides this whole class.
- **A check before admission runs the writer it guards, and discards the
  result.** `check_answers` runs the link step of the writer `apply_answers`
  (`_linked`, through `_link_issues`) for each link answer, and the attribute
  check builds the answered model and asks the validity gate. A
  check that restates the writer's rules admits what the writer then refuses
  (#1289, Q5).
- **Two writers of one fact need a stated precedence and a test that asks
  every reader.** An answer and the catalog's projection both write an
  attribute (#1289, Q1).
  `tests/test_answer_invariants.py` drives the resume graph once for each
  `PROJECTION_EFFECT` reason and asks the model, the catalog and a later
  reader's view for the same fact.

## A new consumer of the facts of a job

For a consumer, the typed graph API is the one reader of the stored record
of a job (ADR 0179). Write a module that reads the facts of a job as follows.

- **Read the job through `katra.graph_api`.** Take a `SystemGraph`, and read
  the nodes, the relationships and the facts through its members. Import no
  record class of `katra.system_model` or `katra.assertions`, read no
  attribute of a record value, and call no function that gives one. The
  `mypy` plugin `tests/record_boundary_plugin.py` refuses each such read in
  the `mypy` run, and
  `test_only_a_module_of_the_boundary_imports_a_record_class` in
  `tests/test_record_boundary_lints.py` refuses the import.
- **In a module under `evals/`, read the typed graph too.** Where a case is in
  hand, take `GoldenCase.graph()`, and where a Report is in hand, take
  `Report.graph()`. Where the module builds a record on purpose or checks
  the record itself, add its name to `HARNESS_READERS` of the plugin,
  under the reason that applies. When a module reads no record, delete its
  entry: `mypy` refuses the entry on line 1 of the module.
- **Name `SystemGraph` in a signature, not `RecordGraph`.** The plugin refuses
  a call of a consumer whose signature names `RecordGraph`. Where the protocol
  does not serve, name the function in `ADAPTER_SITES` with the reason.
- **In a rule of a Framework Package, join facts with `join_scopes`.** Do not
  read the scope of a fact, and do not use the truth value of a lookup with
  `ANY_SCOPE` as a condition on another fact. The plugin refuses such a lookup
  outside the definitions of `JOIN_SITES` and `EACH_SCOPE_SITES`. For a new
  join, add the definition and its count of lookups to `JOIN_SITES`, and add
  its chains to `JOINS` of `tests/test_rule_joins.py`. For a rule that reads one
  fact, add the definition to `EACH_SCOPE_SITES` with the reason (ADR 0034).
- **Give a new member of the API its specification first.** Write in the
  docstring of the member what it gives, so that a second implementation can
  give the same answer from the docstring alone (ADR 0179, section 2). Then
  write that second implementation in `tests/graph_memory.py` from the
  docstring, and add the member to `answers` in `tests/test_graph_api.py`.
  `TestTheTwoImplementationsAgree` holds the two implementations against each
  other on each corpus case and each fixture. `mypy` refuses a `MemoryGraph`
  that does not have a member of `SystemGraph`, because `answers` takes a
  `SystemGraph`.
- **Read the superseded rows only in the writer and the gate.** A row that an
  answer superseded is in `AssertionCatalog.superseded`, not in the entries,
  so a reader of the entries or of `SystemGraph.observations` needs no rule
  for it (ADR 0180, section 5). Only `fact_writes.every_row`, which the writer
  of the answers calls, and the validity gate read the list. The rule "which
  rows of a catalog an answer superseded" of `ONE_READERS` in
  `tests/test_one_reader_lints.py` refuses each other read of an attribute
  `superseded` in `src/`.
