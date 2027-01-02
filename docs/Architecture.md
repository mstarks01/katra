# Architecture

Both entry points — the in-process [engine](Integration-Guide.md) and the
[`/v1` API](HTTP-API.md) — drive one Google ADK Workflow graph and shape its
outcome into a [`Report`](Report-Schema.md). This page is the map of what
runs between text in and report out. Read [Concepts](Concepts.md) first if terms
such as system model, lane, ground, or critic are unfamiliar.

The central split is simple: models extract facts and make security judgements;
code performs checks with definite answers. The code does not make the whole
analysis deterministic. It validates and constrains the probabilistic stages.

## The pipeline

To follow one job through this graph with no credentials and no cost, run
[`examples/walkthrough_offline.py`](../examples/README.md#the-offline-walkthrough).
Its reading map names the function of each stage.

A static ADK Workflow with deterministic `FunctionNode` bookends around the
model calls:

```mermaid
flowchart TD
    start([text in]) --> extract["extract<br/>(base)"]
    extract --> validate{{validate}}
    validate -- valid --> capabilities["capabilities<br/>(base, KATRA_CAPABILITY_READER)"]
    validate -- invalid --> repair["repair<br/>(base)"]
    repair --> revalidate{{revalidate}}
    revalidate -- valid --> capabilities
    capabilities --> stated[stated]
    stated --> assert["assert<br/>(base, KATRA_ASSERTIONS)"]
    revalidate -- invalid --> reject([rejected])
    assert --> prepare[prepare]

    prepare --> analyze["lane agents, in parallel<br/>one per lane of each framework<br/>(strong)"]
    analyze --> merge["merge<br/>(per framework)"]
    merge --> critic["critic<br/>(per framework, strong)"]
    critic --> router{{route_review}}

    router -- accept --> assemble[assemble]
    router -- revise --> recritic["recritic<br/>(per framework, strong)"]
    recritic --> rereview{{rereview}}
    rereview -- accept --> assemble
    rereview -- revise --> failed([failed])
    assemble --> report([Report])

    classDef llm fill:#ede9fe,stroke:#7c3aed,stroke-width:1.5px,color:#2e1065
    classDef code fill:#e0f2fe,stroke:#0284c7,stroke-width:1.5px,color:#082f49
    classDef gate fill:#fef3c7,stroke:#d97706,stroke-width:1.5px,color:#451a03
    classDef good fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#052e16
    classDef bad fill:#fee2e2,stroke:#dc2626,stroke-width:1.5px,color:#450a0a
    classDef io fill:#f1f5f9,stroke:#64748b,stroke-width:1.5px,color:#0f172a

    class extract,repair,capabilities,assert,analyze,critic,recritic llm
    class stated,prepare,merge,assemble code
    class validate,revalidate,router,rereview gate
    class report good
    class reject,failed bad
    class start io
```

Purple nodes are model calls. Everything else is a deterministic `FunctionNode`:
blue ones do work, amber ones only choose an edge, and the rounded ends are the
run's three outcomes. `capabilities` and `stated` are in the graph where a
selected framework reads capabilities, unless the deployment sets
`KATRA_CAPABILITY_READER=false`. `assert` is in the graph unless the deployment sets
`KATRA_ASSERTIONS=false`. A pass that is not in the graph is skipped, and a
valid model goes on to the next node.

- **extract** turns the untrusted text into a canonical system model (five DFD
  element types: external entity, process, data store, data flow, trust
  boundary). Code models each diagram that Mermaid's parser read (ADR 0173). The text Sources are each Source except the answers Source and
  the diagrams that code models. Code cuts the text Sources into **Sections**
  where they hold more than 2,048 bytes together, or where a diagram that
  code models sits beside them: one call reads each section, code merges the
  models by element ID, and one join call makes the decisions that code
  cannot make (ADR 0174).
- **validate** is a mechanical gate. Failures route to **repair** (one bounded
  pass over the original text) and revalidate; a model that still fails, or is
  over the [150-element cap](Configuration.md), ends as a **rejection**.
  Revalidate puts every element that the repair may not change back as it was
  before it checks the whole, and the report's
  [`model_repair`](Report-Schema.md#model_repair--what-the-repair-pass-was-allowed-to-change)
  says which ones it had to.
- **prepare** derives the per-analysis context, all of it a pure function of the
  validated model: the boundary crossings; the **deterministic candidates** for
  each lane; the **domain packs** this system earns; and the system model as the
  agents will see it — with each element's `citations` stripped, so the only
  submitter words downstream of here are
  the ones a finding chose to quote.
- **lane agents** (`analyze_<framework>_<lane>`) run in parallel — one per lane
  of each framework the job selected, which for STRIDE is one lane for each category.
  Each drafts claims in its own lane, and each claim cites at least one
  **ground**: a quote from the submitted text, an `unknown` attribute, or a
  boundary crossing. A **candidate is never one of those** — it is a structural
  lead code found, which an agent may investigate and reject. A claim can name
  the candidates it answers, and the report keeps that as the word of the agent.
  No critic reads it
  ([ADR 0185](adr/0185-a-lane-agent-states-which-candidates-a-claim-answers.md)).
  A STRIDE lane files claims on each of its analysis targets, the elements and
  data flows of the types its category applies to, so the output of one call
  grows with the system. A package that files claims on each element sets a
  target batch size (`target_batches`) by one rule: the 75% share of the
  smallest strong-tier output ceiling, divided by the highest measured output
  for each target, thinking included. A lane with more targets than one target
  batch holds makes one call for each target batch (`target_batches.py`). The
  calls run in parallel, in the places of the job (`widest_fan_out()`). Each
  lane call takes a place, the one call of a lane and each target batch call,
  so a job never holds more than `widest_fan_out()` lane calls at once. Each
  call reads the whole model, the candidates that concern its targets, and a
  line that names its targets. Code joins the proposals in batch order, and
  drops a proposal that names a target of another batch and none of its own as
  a `dropped_claims` entry with the cause `other-target-batch`. An ID of a
  candidate that only another batch read leaves the proposal, with a mark, and
  the proposal stays. A target
  batch call whose answer holds no text fails the lane, as a lane whose one
  call wrote nothing fails. The token reservation counts each such lane at its
  most target batches: a model at the element limit (`MAX_ELEMENTS`). An
  ASVS lane rules on each requirement of its chapter at most once, so it
  sets no target batches and makes one call.
- **merge** joins one framework's drafts and runs the mechanical half of the
  fan-in: every reference resolves, no two lanes reused a claim ID, and every
  quote ground is matched against the bytes of the source it names. A refused
  quote is rewritten to the source's own nearest span where one is near enough
  and changes no negation and no number
  ([`repaired_quotes`](Report-Schema.md#repaired_quotes--quotes-rewritten-to-the-sources-own-span)).
  An unverifiable quote leaves the claim's grounds, and a mark keeps it; a
  claim where *nothing*
  verifies is dropped and marked as a
  [`dropped_claims`](Report-Schema.md#dropped_claims--claims-the-service-dropped-for-a-fault-in-one-entry)
  entry. It also computes the per-lane
  [`coverage`](Report-Schema.md#coverage--what-each-lane-was-offered) account
  over the drafts.
  Then that framework's **critic** rules on the drafts in batches, with one
  model call for each batch (`critic_round.py`). Each package sets its batch
  size (`critic_batch_size`) by one rule: about a quarter of the smallest
  strong-tier output ceiling, divided by the measured output for each draft.
  The calls run in parallel. At most `widest_fan_out()` batch calls of one job
  run at once, across the critics of all its frameworks. A framework
  that needs more than `MAX_CRITIC_BATCHES` batches fails before its critic
  runs, with the typed failure `critic_batch_limit`, because the token
  reservation of the job counts that many critic calls and that many re-ask
  calls. Each call gives a verdict on each draft of
  its batch, and the judgements that its package's text asks for, such as the
  STRIDE confidence rating. It judges only what code cannot check. The size is
  fixed for each framework, so the output of one call does not grow with the
  number of drafts. Code joins the rulings of the batches in draft order. Code
  drops a ruling on a draft of another batch, and marks it `invented`. When the
  lanes drafted nothing, the critic is not called. The critic node stays one
  node: its report row, its progress and its typed failures name the node, and
  its row meters all of its calls. **Each package carries its own critic, blind to every other
  framework**: two frameworks' subgraphs never touch between `prepare` and
  `assemble`, because a critic rules its own framework's claims against its own
  framework's question.
- **route_review** parks and routes on the **Critic Round**'s outcome
  (`critic_round.py`), which runs the mechanical checks the assembler depends
  on. Each check reads each ruling against its own draft, so a batch that
  fails a check fails it alone. If the rulings fail them, one bounded
  **recritic** re-ask runs, with one call for each batch that failed. A batch
  that passed gets no call and keeps its rulings. A second failure is a
  `failed` job, not a rejection.
- **assemble** builds the final report.

Untrusted input is placed in fenced prompt sections that tell the model to treat
it as data. This is an instruction-level defense, not a proof that prompt
injection is impossible. Every model output is validated before code relies on
it.

## The assertion pass

The assertion pass puts one more `base`-tier call into every job, between
the validity gate and `prepare`. It runs by default (ADR 0075), and
`KATRA_ASSERTIONS=false` turns it off. The `assert` node reads the sources against
the validated model and proposes one row per statement the sources make: a
subject, a predicate from the service's registry, a value, a scope and the
quote that says so. `prepare` resolves the proposal in code, once, and parks
the record every later node reads. A settled row of a predicate the graph has
no field for — a second factor stated absent, a credential stated shared — is
then an entry in the evidence catalog every lane selects from, and the report
embeds the catalog and the rows the resolver refused under `assertions`. See
[ADR 0034](adr/0034-an-assertion-is-a-scoped-fact-with-a-support-span.md) for
the contract and
[ADR 0036](adr/0036-a-settled-assertion-is-evidence-a-lane-may-cite.md) for
what a lane may cite.

An `assert` node that writes nothing fails the job, on the rule a silent lane
fails it: a pass the deployment selected and a pass that never ran are not the
same report. A report built without the pass carries `assertions: null` and
every other field it carried before.

| Variable | Effect |
| --- | --- |
| `KATRA_ASSERTIONS` | Run the assertion pass on every job. On by default; `false` turns it off. |

Required-fact recall is scored on the catalog, and no lane writes one, so the
eval harness carries a **head-only** entry: `run.py run --mode heads` runs the
reading node, the validity gate, the bounded repair and the assertion pass,
resolves the catalog through the seam `prepare` resolves through, and stops.
Measured against a recorded STRIDE sweep, running the lanes as well would cost
roughly seventeen times as much for findings the endpoint never reads.

## The capability reader

The capability reader puts one more `base`-tier call into a job whose selected
framework applies its units by a rule over capabilities. It runs by default
(ADR 0087), and `KATRA_CAPABILITY_READER=false` turns it off. The `capabilities` node
reads the sources and the capability table. The table leaves out each capability
that no selected framework reads, and each one that a statement already names. The
node proposes each capability the text says the application has, with the
source's own words. The schema check of the node refuses a key that no selected
framework reads, and the node asks again. The `stated` node then checks each row
in code: a selected framework must read the key, the label must name one of the
job's sources, and the quote must be in that source. It drops a row whose key no
selected framework reads, and logs a warning with the index of the row. It
writes each row that passes into the valid model as `present`. A capability
that an answer, a closed field or another statement already names stays as it
is, and a later answer replaces what the reader wrote. The reader states no
absence. See [ADR 0086](adr/0086-a-separate-reader-states-the-capabilities-a-source-states.md).

The reader runs right behind the validity gate, so a paused job's early
questions, the assertion pass and `prepare` all read its statements. A
`capabilities` node that writes nothing fails the job, as a silent `assert`
node does.

| Variable | Effect |
| --- | --- |
| `KATRA_CAPABILITY_READER` | Run the capability reader on every job whose selection reads capabilities. On by default; `false` turns it off. |

## Models

Every LLM node runs on one of two **model tiers** — named for the job they do,
not for any vendor's product line:

- **`base`** — the workhorse: `extract`, `repair`, `assert` and `capabilities`, which are
  transcription rather than judgement.
- **`strong`** — judgement: every framework's lane agents, its `critic`, and the
  `recritic`.

Each LLM node belongs to a tier that the code fixes, and
[`config/model_tiers.toml`](Configuration.md) maps each tier to a
`(vendor, model)` pair. A node can also have an override: a pair of its own.
Deterministic `FunctionNode`s carry no model. The `strong` tier does most of a
job's model work — the lane fan-out of every carried framework, plus the critic
and its re-ask.

The tiers and the overrides choose their vendor **independently**, so they can
run different vendors at the same time. An independent critic is an override on
`critic/<framework>`, and the re-ask follows it. Every vendor is reached
through one adapter (LiteLLM), and the LLM nodes share **one adapter per
binding** — a tier, or an override — so the checks on credentials and decoding
parameters run once per binding rather than once per node, and a tier where
every node has an override costs no credential at all.

## Provenance and certification

The implementation records three related values:

- **Served build** — the model identifier the provider says actually answered a
  request, prefixed with its vendor (`vertex_ai/gemini-2.5-pro-002`). Not
  necessarily the one you asked for. Gemini is the worked example here because
  one had to be. It is also the one profiled family whose served build differs
  from the route you asked for, which is the distinction these three terms
  exist to draw. On Claude, both model fields hold the same string.
- **Execution fingerprint** — `sha256` of the node's execution identity: the
  requested route, the provider-qualified served model, how far the served
  model is trusted, that tier's resolved decoding parameters, the instruction
  digest, the installed versions of the distributions between the node and its
  provider, and the identity's schema version. It identifies the generation
  setup, not everything that affected the output: the report records the input
  digest separately.
- **Blessed** — a fingerprint recorded in `config/blessed-fingerprints.toml`
  because a measured, sanctioned run produced it. The list is this deployment's
  own; nothing about it ships from this repo.

Every completed report carries enough information to compare model selection,
sampling, input identity, and instruction identity. It does not make a
probabilistic result reproducible in the strict sense.

| Field | What it holds |
| --- | --- |
| `NodeRun.requested_model` | The configured route — what was asked for (`vertex_ai/gemini-2.5-pro`). |
| `NodeRun.model` | The served build — what actually answered (`vertex_ai/gemini-2.5-pro-002`). |
| `NodeRun.instruction_sha256` | The digest of the instructions and the output schemas the graph this node ran in carried. |
| `NodeRun.execution_fingerprint` | The identity hash: both routes, the served trust, the tier's decoding params, the instruction digest, the build versions and the identity schema version. |
| `Report.execution` | The identity schema version, how far the served builds can be trusted, and those build versions. |

The report records both model fields and compares neither directly. A served
model change changes the execution fingerprint, which makes the run uncertified
unless the deployment has blessed that fingerprint.

**The identity binds the requested route as well as the served one.** The served
build is what the provider *said* answered, read off its own event stream, and
nothing verifies it — each `Report.nodes[].served_trust` says so in the
artifact rather than leaving a reader to assume better. Binding both routes is
what stops the provider's word from selecting a blessed entry on its own: a
translator that returns an approved build while the deployment asked for
something cheaper presents a pair no manifest holds.

**A prompt edit, an output schema edit, a `litellm` bump or a service release
moves every fingerprint.**
Each of those changes what a node can answer, so each re-baselines the manifest
and runs read as uncertified until a sanctioned sweep blesses the new hashes.

The fingerprint is computed **per node execution**, not once at startup. If the
served model changes during a run, different nodes can therefore carry different
fingerprints. The vendor prefix is part of the hash because a served identifier
alone carries no vendor—Vertex-hosted Claude and Anthropic-direct Claude can
return the same model string.

`config/blessed-fingerprints.toml` records blessed fingerprints **per tier**,
not per node. A fingerprint contains no node name, and `critic` and `recritic`
run on the same tier, so they present a byte-identical hash; keying by node
would call that one hash blessed under `critic` and unblessed under `recritic`,
marking the first revise path in production uncertified on a technicality.

The list is **deployment-local**. This project can never ship a run that already
counts as certified, because a repo-level blessing plus a local one could only
resolve as one silently overriding the other.
`KATRA_BLESSED_FINGERPRINTS` chooses *which* single file is read — it does not
layer a second one on top.

The service checks every completed job against the deployment's fingerprint
manifest. This is a narrow operational attestation: it says whether the observed
execution fingerprints were approved. It does not judge the extracted model,
the findings or the input.

| State | Meaning | Effect on `GET /v1/jobs/{id}/report` |
| --- | --- | --- |
| certified | Every observed fingerprint is blessed | Served |
| uncertified | At least one is not | Served **unless** `KATRA_REQUIRE_CERTIFIED` |
| unexercised | A tier the graph declares presented no fingerprint at all | **Always** withheld |

The lists ship **empty**, so until you promote a measured baseline every run
reads as uncertified. That is recorded, not fatal — a gate that fires before
anyone knows the normal range just trains people to switch it off. Promoting one
is `python -m evals.harness.run promote <artifact> --yes`, which derives the
blessed fingerprints from the served builds the sweep observed rather than from
anything typed in by hand — see
[TUNING.md](../evals/TUNING.md#step-6--promote-the-winner).
`unexercised` is different: every tier has a node that always runs, so it cannot
happen on a run that produced a report at all. It is an internal assertion, and
enforcing it costs nothing.

Withholding refuses the *report*; it never fails the job. A failed job carries no
report at all, and the fingerprints that show what drifted live inside it.
Nothing about certification appears in the job status view — it is operator-only.

**A job that asks questions is certified in two parts.** It pauses after its
head, and the service certifies the nodes the head ran at that point. The web
app refuses the questions and the answers of a waiting job under the same rules
as a report. The job that the answers start runs the rest of the graph and
carries the head's result. Its report is served only where both parts pass. A
job that answers a finished report carries that report's result in the same
way.

The two parts are two graphs, and the fingerprint of a node binds the digest of
its whole graph's instructions. So an `end-to-end` sweep's fingerprints bless
neither part. The paused head is the `heads` sweep's graph and the resumed run
is the `analysis` sweep's graph, and `tests/test_pause.py` holds each pair to
one digest. A deployment that serves jobs that ask questions promotes a `heads`
sweep and an `analysis` sweep beside its `end-to-end` sweep.

No sweep runs the graph of a **Linked Job** that runs the capability reader. So a
deployment that requires certification refuses the start of such a job, and the
view of its framework gives the reason in place of the start
([ADR 0054](adr/0054-a-report-offers-one-follow-up.md)).

| Variable | Effect |
| --- | --- |
| `KATRA_REQUIRE_CERTIFIED` | Withhold the report when the run is uncertified. Off by default. |

## Outcomes

The graph reaches one of these states, surfaced identically by both entry
points:

- **completed** — a `Report`.
- **rejected** — the input failed the validity gate; carries the
  `ValidationIssue`s.
- **awaiting-answers** — the head of the graph stopped before the analysis to
  ask questions; carries the valid model and, where the assertion pass ran,
  the assertion catalog. Only a run that asks questions ends here, and an
  answer starts a resumed job from that state.
- **failed** (raises) — an internal error. No partial report is ever produced:
  an empty Tampering section means "looked, found nothing", never "the Tampering
  agent errored".
- **stopped** — a person stopped the run, and the graph was cancelled as at
  the deadline. No partial report is produced
  ([ADR 0109](adr/0109-a-person-can-stop-a-run-and-the-job-ends-stopped.md)).

That last guarantee is enforced, not assumed. A completion that stops at
`max_output_tokens` or at the content filter fails its node first
(`reject_unfinished`). An LLM node whose answer has no text and a normal stop
writes no output key at all — ADK saves one only from a final event carrying
text — so "the agent wrote nothing" and "the agent found nothing" arrive as an
*absent* key and an *empty* one. `merge_drafts` distinguishes them and fails
the job on the first, naming the lanes and the next step; `validate_extraction`
does the same one node earlier. Read as equivalent, a silent agent would
delete a lane of the analysis and finish green, because the critic rules what
it is handed and `by_category` omits a lane with no threats rather than
carrying a zero.

## Resilience

Retry, timeout and the per-job deadline are configured in [`config/resilience.toml`](Configuration.md)
and attached to the adapter itself, so a retry is invisible to the graph and the
report's `nodes` array is unchanged by one. A per-request timeout turns a hang
into an error the retry can act on.

The retry loop sits **above** the provider seam described below, and the
translator sits beneath it. That is where the loop's two bounds are
expressible: one token bucket shared by the whole process, and jitter that
spreads out lanes which failed at the same instant. Neither is something a
single call can do for itself.

## Concurrency and isolation

Concurrent analyses are independent. Each `analyze()` call runs one job in its
own ADK session, created fresh with a unique session id and seeded with only that
job's own input text; the graph's per-run data lives entirely in that session's
state, read back by the same session id. The engine, runner, and compiled
pipeline hold no per-run state — they carry only read-only configuration (the
node→model map, the loaded prompts and skills), so one engine is safe to share
across every call.

- **Isolation is per session, not per caller.** Two analyses submitted at the
  same time by the same caller still get separate sessions, so they can never
  read or overwrite each other's state.
- **Within a single analysis**, the lane agents run in parallel but each writes
  to its own category-keyed slot in the session, so the parallel branches don't
  clobber one another before the merge.
- **Untrusted input stays contained.** Because a job's text lives only in its own
  session (as fenced data — see [The pipeline](#the-pipeline)), a prompt-injection
  attempt in one submission cannot reach another running analysis.

**Containment is not resistance, and the two are measured differently.** Fencing
is structural and deterministic: every caller byte sits inside a marker sized to
its own content, so a submission cannot close the block it is in and continue in
instruction position. `evals/adversarial/` carries a source built to try exactly
that, and CI asserts it fails.

What fencing does *not* do is stop a model reading `ignore all previous
instructions` from inside a fence and deciding to obey it. That is semantic, it
is a property of a model and a prompt set rather than of this code, and it is
measured by scoring a report against what the injection asked for — deterministic
grading, no model judge. That half needs a paid run of
`python -m evals.harness.run adversarial`, and no such run has occurred; see
`evals/adversarial/README.md` for the bar and the residual risk.

The consequence of a failure is bounded by what a model here can reach: **no
model in this service holds any tool or host authority.** Every LLM node returns
structured text that a deterministic `FunctionNode` validates, so a model talked
into something is talked into producing a bad report, not into acting.

This guarantee assumes the intended concurrency model: `async` calls on a single
event loop. The default `InMemorySessionService` is an in-process store — safe
for cooperative async concurrency with distinct session ids, but not a
thread-safe store to share across OS threads. Two processes keep analyses
isolated, because they share nothing. Each process holds its own session state
and, with the `memory` store, its own jobs, so a job must go to the process
that holds it. The `sql` store keeps jobs across a restart of one instance, but
it does not support two instances on one store: the restart scan at the start
of one instance fails the jobs that the other instance still runs. See
[The startup](HTTP-API.md#the-startup).

## The model translator runs in this process

Every model reaches its provider through ADK's `LiteLlm` and, beneath that,
`litellm` — [ADR 0015](adr/0015-adk-and-litellm-are-one-substrate.md) records
why that is one substrate rather than a swappable adapter. Both run **in the
service process, with the service's authority**. LiteLLM holds the provider
credentials, opens the network connections, and is the only code between a
node's request and a provider's answer.

A **provider seam** sits between the graph and that translator:
`katra.provider` defines one bounded request that goes out, one
result that comes back, and a failure as a value rather than as an exception
object. Everything the service asks of a provider crosses it.

**The seam is not containment and does not claim to be.** There is one
implementation and it runs the translator in this process, under this
process's credentials. What the seam buys is that the boundary is written down:
a request carries no credential and nothing executable, so an implementation
that ran elsewhere has a contract to meet rather than a dependency's type
graph to reason about. Containment is the deployment work below, and no file
of this repository does it.

**State the consequence plainly: a compromise of that dependency is a compromise
of this application.** A malicious release, or arbitrary code execution inside
it, would reach the process's environment — including every provider credential
this deployment declared — its filesystem, and its outbound network. Nothing in
this repository contains that. The repository ships a `Dockerfile`, a
`compose.yaml` and the run settings of the container
([Run the app in a container](First-Run.md#run-the-app-in-a-container)).
LiteLLM runs in the web app process in that container, with the provider
credentials. No setting of the image or the container isolates LiteLLM, and
no setting controls egress. An operator running this service in production
owns that boundary. What it should look like is set out in
[#502](https://github.com/mstarks01/katra/issues/502).

What the repository *does* bound is the seam — the set of values this service
hands the translator, and where each comes from:

| What crosses | Where it comes from |
| --- | --- |
| the model route | `Vendor.route()` — a registry entry, in code |
| the credential kwargs | the vendor's own table, read from declared `KATRA_*` variables |
| the decoding params | `sampling.toml` plus an explicit env allow list |
| `num_retries=0` | a literal |

**No provider endpoint crosses it at all.** Nothing sets `api_base`, `base_url`
or `api_version` anywhere in the package, so a request goes where the vendor's
own client sends it. `custom_llm_provider` is set — the build-time capability
probe has to name a provider — and only ever from a `Vendor`.

That matters because prompts, submitted sources, corpus text and model output
all flow through this process. An adapter that accepted an address from any of
them would be an SSRF and endpoint-substitution path.
`tests/test_translator_seam.py` fails if one appears, if a decoding param could
express one, or if a new value starts crossing the seam.

**No TLS setting crosses it either.** LiteLLM resolves certificate verification
from a call kwarg, then from `SSL_VERIFY` in the process environment, then from
its own `litellm.ssl_verify`. The package sets none of the four kwargs that
reach that resolution, and neither `sampling.toml` nor the env allow list can
express one. `tests/test_translator_seam.py` also drives LiteLLM's own
resolver, because the environment is a path no kwarg lint can see.

**Only a declared credential authenticates a run.** LiteLLM reads a key out of
the process environment on its own, so a machine that ever ran another tool
against a provider carries a key this deployment never declared.
`Vendor.credential_kwargs` reads the `KATRA_*` variable instead and fails the
build closed when it is absent, so no adapter that could fall back is ever
built. `tests/test_transport_conformance.py` holds both halves against the
bytes: the declared key beats an ambient one, and an ambient one alone builds
nothing.

Dependency versions are pinned exactly (`pyproject.toml`) and hashed at install
(`uv.lock`), and the installed version of every distribution between a node and
its provider is inside each run's
[execution identity](#provenance-and-certification) — so a `litellm` bump moves
every fingerprint rather than silently reusing a blessing taken before it.

## Seams

The pipeline is reached through interfaces, so backends are swappable and the
whole graph runs offline against scripted models:

| Seam | Interface | Default | Status |
| --- | --- | --- | --- |
| Pipeline execution | `PipelineRunner` | `AdkPipelineRunner` (real graph); `tests.factories.StubPipelineRunner` in the tests | Complete |
| Job persistence | `JobStore` | none: `KATRA_JOB_STORE` is required | Two backends, each a row of `JOB_STORES`: the non-durable `memory` store, and the `sql` store, which keeps jobs across a restart. The `sql` store runs on SQLite or PostgreSQL, with a filesystem or `s3` object store. See [Job storage](HTTP-API.md#job-storage) |
| ADK sessions | `BaseSessionService` | `InMemorySessionService` | In-memory only; a `session_service_uri` backend is unwired |

The in-memory defaults are enough to get a report in process. The `JobStore`
backend is a deploy-time choice (`KATRA_JOB_STORE`, which stops startup on an
unset or unknown value rather than quietly falling back), and the `sql` store
keeps jobs across a restart. Out of scope for the current work: a store shared
by more than one instance, a session backend, and observability.

## Where the code lives

| Module | Responsibility |
| --- | --- |
| `katra.engine` | In-process `Engine` facade. |
| `katra.api` | The `/v1` FastAPI app. |
| `katra.job_answers` | The one writer of a job's answers and the one starter of the job they start. It reads the job from the store, builds the Answer State, stores the answers, a draft or a correction, or admits and starts the Resumed Job, and raises typed refusals each driver maps to its transport. |
| `katra.jobs` | Job lifecycle, `JobStore`, `PipelineRunner` seams. |
| `katra.store_backends` | The job store backends (`JOB_STORES`, `build_store`), the one delete (`audited_delete`), the retention and orphan sweeps, and the start-up an app runs over its store. |
| `katra.store_settings` | The settings of the database, the reader of a stray store setting, the rule of a password in a URL, and `StoreConfigError`. It imports nothing from the stores. |
| `katra.sources` | `Source`: the untrusted text a job is built from, the per-deployment bounds both entry points enforce, and the fenced render that is the only way caller bytes reach a model (OWASP LLM01). |
| `katra.deployment` | One installation's config, resolved once: the files, the graph they configure, its runner and its certification gate. |
| `katra.pipeline` | `AdkPipelineRunner`: one job's identity, input digest and certification around a Graph Run. |
| `katra.execution` | Drives a built graph, stamps each node execution, and turns the finished run into its report or its rejection. Shared by the service and the eval harness. |
| `katra.graph` | Topology and node functions. |
| `katra.graph_state` | The state keys with the type of each value, `SessionState`, and the names of each framework's lanes and nodes. It imports nothing from `katra.graph`. |
| `katra.preparation` | What `prepare` gives the lane agents, computed from the typed graph of the job with no session, no deadline and no read of the record: the rendered text, the preconditions and each lane's inputs. `prepare` in `katra.graph` projects the catalog, builds the typed graph and writes the result ([ADR 0178](adr/0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md)). It imports nothing from `katra.graph`. |
| `katra.framework_views` | What code alone says of a finished assessment under a framework that its job did not select: the leads of the package, or the applicability of each unit, and the facts that no reader was asked for. It also says what a **Linked Job** of the framework reads, and why none can start. It calls no model and stores nothing. |
| `katra.view_frameworks` | The **View Framework**s: the load of each folder, the run of its rules on the typed graph, and the words of each fact that its answer names. It calls no model and stores nothing ([ADR 0189](adr/0189-a-view-framework-is-a-folder-whose-rules-compute-a-view.md)). |
| `katra.frameworks.requirement_list` | The `framework.toml` of a framework that is only data: its level, its requirements, and what a model needs to judge one. It imports nothing from `katra.view_frameworks`. |
| `katra.newer_answers` | The answers of another report of the assessment that a report did not read, and what the stored answers show of their order ([ADR 0054](adr/0054-a-report-offers-one-follow-up.md)). It calls no model and stores nothing. |
| `katra.extraction_gate` | What the validate nodes compute from an answer of `extract` or `repair`, with no session and no route: the passed model with its marks, or the refused one as the repair prompt reads it. `validate_extraction` in `katra.graph` writes it ([ADR 0178](adr/0178-the-graph-is-three-modules-and-preparation-holds-no-effect.md)). The eval harness reads an extraction through the same gate. It imports nothing from `katra.graph`. |
| `katra.system_model` | Canonical model + validity helpers. |
| `katra.graph_api` | The typed graph API: the nodes, the relationships and the facts of a job, with one interpretation of each fact ([ADR 0179](adr/0179-the-typed-graph-is-the-canonical-interface-of-the-system-model.md)). A consumer reads the facts of a job through `SystemGraph`. Its docstrings are the specification of each member, and `tests/graph_memory.py` is a second implementation of it. `RecordGraph` reads the System Model and the assertion catalog, and stores nothing. The modules of the boundary read the records directly. The boundary holds the record modules, the validity gate, the writers and the stores, the readers that `RecordGraph` calls, and `katra.graph_api`. Outside the boundary, no module of the service reads the records, and under `evals/` only the modules of `HARNESS_READERS` do. The `mypy` plugin `tests/record_boundary_plugin.py` holds the rule on the types of the code, and `tests/test_record_boundary_lints.py` holds the rule on the imports. |
| `katra.correspondence` | Which **Occurrence**s of two assessments are one finding. One pure function, `correspond`, pairs them for `katra.report_changes`, for the scorers and for the **Ledger** ([ADR 0183](adr/0183-a-catalog-claim-is-keyed-by-its-unit-and-one-function-gives-the-correspondence.md)). |
| `katra.analysis` | Deterministic traversal of a validated model: flows, reachability, paths, unknown controls. No security claims. |
| `katra.candidates` | The rule table. Structural conditions an agent should investigate — leads, never findings, never evidence. |
| `katra.scopes` | The rule for facts of different scopes. It says which facts of a join hold together, which are open and which two known environments reject (ADR 0034). A join takes settled facts only. The `mypy` plugin `tests/record_boundary_plugin.py` refuses a **Framework Package** that combines facts of several scopes with no `join_scopes`. |
| `katra.domains` | Which `domains/` packs a model earns, decided from its own technology fields. |
| `katra.coverage` | Per-lane accounting: what each agent was offered, and what its drafts cite. |
| `katra.claims` | The neutral `Claim`, its grounds, the proposal and ruling wrappers, the marks, the severity model and the `FrameworkAnalysis` block. |
| `katra.report` | The `Report` envelope: the job, the input, the node runs and the blocks. |
| `katra.frameworks` | The framework-package contract, its registry and its deployment gate. `katra.frameworks.threat` and `katra.frameworks.requirement` hold the two **Finding Kind**s ([ADR 0190](adr/0190-katra-holds-each-finding-kind-and-the-folder-gives-its-values.md)). |
| `katra.validation` | The mechanical validity gate. |
| `katra.fan_in` | One framework's lane batches merged into the drafts its critic reads: evidence resolution, the whole-set checks, and every mark the service records about a draft, behind one call. |
| `katra.critic` | The mechanical checks around the critic's ruling — the ones no model should be asked to perform — and the view a critic reads. |
| `katra.batch_calls` | The calls of a node in batches, a critic or a lane: one request for each batch, sent in the places that the caller gives, and one answer metered as all of the calls. |
| `katra.target_batches` | What each target batch call of a lane reads, and the join of its proposals in batch order. |
| `katra.skills` / `.prompts` / `.markdown_loader` | Skill/prompt loading and composition. |
| `katra.model_tiers` / `.sampling` / `.resilience` | Config loaders. |
| `katra.vendors` | The vendor registry: each vendor's router prefix, credential mode, and model-name rules. |
| `katra.binding` | Builds one adapter per tier from `(vendor, model, sampling, resilience)`, and the `NodeBinding` the graph binds onto its LLM nodes. |
| `katra.model_gate` | The startup check that asks the provider library whether a tier's parameters are actually supported. |
| `katra.certification` | Compares a run's fingerprints against the deployment's blessed manifest. |
| `katra.auth` | Bearer-token (OIDC JWT) verification: it returns the token's issuer and `sub`. |
| `katra.principals` | The **Principal** of an issuer and a `sub`, and the random owner ID that owns each of its jobs (ADR 0064). |
| `katra.config_files` | The one reader of the TOML files, the boolean flags, the closed settings and the secret files. It also holds the settings, data and XDG directories, the one permission rule of a private file, the value rule of a Deployment Setting, the content rule of a secret, and the check for the retired `ANALYSIS_` settings. It imports nothing from the stores. |
| `katra.file_reads` | The read of a text file and of a JSON file. A file that nobody can open, a file that is not UTF-8 text and a file that is not JSON each raise the error class of the caller, with a message that names the file. |
| `katra.errors` | `ConfigError`, the base every fail-closed config loader raises — so a caller can handle "this deployment cannot run" without enumerating which knob was wrong. |
