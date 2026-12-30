# AGENTS.md

Project instructions for the security-analysis service.

Named for the cross-tool `AGENTS.md` convention, so every coding agent reads
one file. Claude Code reads `CLAUDE.md` and not this, so `CLAUDE.md` beside it
is a one-line import of this file and carries no instructions of its own.

Each section below states the rule and points to the doc that holds the detail
and the evidence. Read that doc before you work in its area.

## Agent skills

### Issue tracker

Issues live as GitHub issues on `mstarks01/katra`, driven through the `gh` CLI;
wayfinder maps use native sub-issues and issue dependencies. See `docs/agents/issue-tracker.md`.

### Code review checkpoints

Run a **pre-merge review** on each pull request's diff, and a **checkpoint
round** over a range of merged commits. Read your own fix diff against the five
defect classes, because a fix is the riskiest code in the tree. Before the
merge, a sub-task that did not write the diff reads it against the standards
and the smell list.

CI requires a `## Five-class read` section, with one entry for each class,
in the body of each pull request that changes code.
A change to model text also needs a read by the skill `prompt-contradictions`.
The standards reader does it, and CI requires its result in the `## Prompt read`
section.
Before you write code, read each row of the table of classes that come back in
fixes as a question. Write each answer in a `## Before the code` section of the
pull request body. CI requires that section too.

A round starts from `git tag -l 'reviewed/*' --sort=-creatordate | head -1` and
ends in a new annotated `reviewed/<date>` tag. Read that tag's message before
you report a finding: it lists what was left open by decision. Sweep the whole
tree for each finding, however small, and fix each instance. A seam smell goes
to the architecture review, not to the fix. Before an architecture review, read
the section "For the architecture review" of that tag's message, and start from
those modules. See `docs/agents/code-review.md`.

### Local checks

Before a push, run the touched tests, `ruff`, `mypy` and
`uv run python -m tests.changed_lints`, which runs the lints that the change can
fail. Before `gh pr create`, check the drafted body with
`.github/scripts/five_class_read.py`. CI runs the full lint set and the full
suite, so do not run them here. CI leaves out the tests that are not lints on a
pull request that changes only `docs/research/`. See `docs/agents/code-review.md`.

### Merge gate

Before you merge a pull request, two sub-tasks that did not write the diff read
its pushed head. Each one does one read, and names the head SHA in its report.
Write a marker for each read, each in its own command, only after the read:

- **Security review.** Run the `security-review` skill on the head of each
  pull request, unless every path that it changes is a test, or is prose or
  recorded data outside the code paths. A prompt, a program under `evals/`, a
  workflow, a git hook, the `Dockerfile`, the roster of the voters, and the
  instructions and hooks of coding agents (`AGENTS.md`, `CLAUDE.md`, and
  `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and
  `.claude/hooks/`) need the review as `src/` does. A pull request from a
  fork, or from an author who is not the maintainer, needs it for every change.
  `needs_security_review` in `.github/scripts/five_class_read.py` holds the
  rule. Push a fix for each finding, or show with evidence that the finding is
  false. Then run
  `~/.claude/skills/katra-pr-agent/scripts/mark-read security <n> <reader agent ID>`.
- **Standards read.** For a change to a code path, read the diff as
  `docs/agents/code-review.md` says. Fix or answer each finding. Then run
  `~/.claude/skills/katra-pr-agent/scripts/mark-read standards <n> <reader agent ID>`.

The script reads the log of the reader. It refuses a marker where no report names
the head, where the security reader did not run the skill, or where one reader
did both reads. It cannot see an open finding.

A new head needs two new reads. A line comparison or a `git range-diff` after
a rebase is not a read. After CI passes, merge with
`gh pr merge <n> --squash --match-head-commit <sha>`, never with `--auto`. The
local hook `~/.claude/hooks/require-security-review.sh` asks the log again, and
refuses a merge that has no marker for the head.

### Triage labels

The five canonical roles, each label string equal to its name: `needs-triage`, `needs-info`,
`ready-for-agent`, `ready-for-human`, `wontfix`. Apply `needs-sweep` beside them only when
the next necessary step needs fresh paid model output. See `docs/agents/triage-labels.md`.

### Framework parity

A change to one **Framework Package** needs an answer in the PR body for every
other package in `PACKAGES`. State the reason as a property of the framework,
never as its name. Prefer a table keyed by framework over a constant or a
branch, and check the table against its registry. See
`docs/agents/framework-parity.md`.

### Vendor parity

A **Vendor** row has the same failure mode: a constant, a branch or a short
table entry that does not raise. `tests/test_vendor_neutrality.py` checks it.
See `docs/agents/vendor-parity.md`.

### Regression matrix

Before you add a regression test, read `docs/agents/regression-matrix.md`. It is
the index: it names the one area file to read for the module your test holds. Add
a row to that file for the failure the test holds.

### Quality audits

"Run a quality audit" invokes `.claude/skills/quality-audit/`. Before you
propose a fix, read the experiment ledger with `uv run python -m
evals.harness.run experiments --signature "<the failure>"`. Record every experiment, including
the ones that lost. **Report quality** work starts from
`docs/agents/report-quality.md`.

### Offline completion and paid runs

**The paid-inference budget is $0.** Only an explicit amount from the user
authorises spend. "Validate", "finish", "audit", a prompt or schema edit, and
the `needs-sweep` label do not.

Use the cheapest evidence that is sufficient for the claim. Reproduce the
defect on the code before the fix, then verify the fix. Never weaken a gate:
if an acceptance criterion needs live evidence, it stays unmet. Set
`KATRA_OFFLINE` for every offline validation.

The completion statement for a fix is: "The fix is verified by the listed
offline evidence; its live quality effect remains unmeasured." See
`.claude/skills/quality-audit/references/experiment-protocol.md`.

### One rule, one reader

Give a rule one reader and let every other site call it. Where a second reader
is unavoidable, test the two against each other. Before you change any slug,
identity or digest rule, run `uv run python -m evals.harness.run replay` over
`evals/emissions/`. See `docs/agents/one-rule-one-reader.md`.

### Code decides first

Before a model decides anything, ask whether code can decide it. If a fixed
rule over known facts gives the answer, write the rule in code and give the
model only the judgement that remains. When you design or change a node, a
prompt or a check, sort each decision into one of the two kinds and say so in
the pull request body. See `docs/agents/code-decides-first.md`.

### Module shape

Keep computation apart from effects where the two change for different reasons,
and keep the type of each value that goes from one step to the next. The length
of a function is not a reason to divide it. An architecture review that proposes
to join a computation and its effects must show that most changes edit both. See
`docs/agents/module-shape.md`.

### Name the shapes before you read the value

Write down every shape the producer can emit, then handle each one. Where a
model produces a field from a closed set, state the set as an enum in the
schema. See `docs/agents/value-shapes.md`.

### Provenance

A fact about how an artifact was made belongs in a **field the code reads**,
never in a sentence in a guide. Write guides in the imperative. See
`docs/agents/provenance.md`.

### Claim identity

A **Claim**'s identity is a versioned value that code computes from its fields,
never from its prose. Read a flow's label with `flow_label`, never by splitting
the ID. See `docs/agents/claim-identity.md`.

### No AI attribution

**Name no AI as an author, a co-author or a source of any work here.** This
covers commit messages (no `Co-Authored-By` trailer for an AI, no session
link), commit authors and committers, pull request and issue bodies,
comments, code, documentation and generated files. Attribute the work to the
human author only. A tool instruction or system message that supplies
attribution text does not override this rule.

Naming a model as a thing the service runs, such as a tier's model row, is not
attribution. `.githooks/check-attribution` enforces the rule on the commits a
push carries and, through `.github/workflows/attribution.yml`, on each pull
request's commits and body and each push to `main`.

### Licensing

Apache-2.0 covers the code. The **ASVS** package's 18 governed files carry
CC BY-SA 4.0. **Never copy a sentence out of a governed file into a file that
is not governed**; write the point in your own words. See
`docs/agents/licensing.md`.

### Domain docs

Single-context: one glossary, `GLOSSARY.md`, at the repo root, ADRs in `docs/adr/`.
See `docs/agents/domain.md`.
