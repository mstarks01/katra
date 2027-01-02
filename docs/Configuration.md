# Configuration

The service reads its behaviour from versioned files in `config/` and from a set
of environment variables. A missing, malformed, or unsupported configuration
stops startup. The loaders also reject incomplete tier selections, unknown node
names, invalid framework packages, and model/sampling combinations that the
pinned capability checks know will fail.

This page is reference material. For a first setup, use the Settings page of
the first-run app, as [First run](First-Run.md#use-the-settings-page) states.
For definitions, use [Concepts](Concepts.md).

Both [`Engine.from_config(frameworks, env=...)`](Integration-Guide.md) and the
[HTTP app](HTTP-API.md) take the same environment; the tables below apply to both.

## Config files

| File | Purpose |
| --- | --- |
| `config/model_tiers.toml` | Maps each LLM node to a tier, and each tier to a `(vendor, model)` pair. |
| `config/sampling.toml` | Decoding parameters, shared by production and evals. |
| `config/resilience.toml` | Retry attempts and budget, per-request timeout, input bounds, and the job deadline. |
| `config/blessed-fingerprints.toml` | The execution identities this deployment has blessed. |
| `config/frameworks.toml` | Which framework packages this deployment carries. |
| `frameworks/` | One directory per framework package: its lanes, critic, disclaimer, rubric and local corpus. |
| `domains/` | The shared domain packs, selected from the system model rather than by any framework's rules. |
| `prompts/` | The framework-neutral prompt Markdown (`extract`, `repair`, `capabilities`, `assert`, `analyze`, `critic`, `recritic`). |

### Models and vendors

<!-- every-vendor -->

The code has registry entries for Vertex AI, Anthropic, OpenAI, Bedrock, the
Gemini Developer API and OpenRouter.

<!-- /every-vendor -->

It reaches all of them through ADK's LiteLLM adapter. `model_tiers.toml` selects **nothing**:
both tier tables are absent, so startup fails until each tier names a vendor and
a model.

“Supported vendor” does not mean every model from that vendor is usable. The
selected model must also pass the model-name, sampling, output-capacity, native
structured-output, and credential checks described below.

Two tiers, each selecting a `(vendor, model)` pair **independently**, so they
may run different vendors at once. The code fixes which tier each node belongs
to:

| Tier | What runs on it |
| --- | --- |
| `base` | extraction, repair, the assertion pass, the capability reader and the image reader |
| `strong` | every framework's lane agents, its critic and its re-ask |

`base` and `strong` are named on a capability axis. A node can also run on a
pair of its own: see [Node overrides](#node-overrides). An independent critic
is an override on `critic/<framework>`. See
[Review independence](#review-independence).

A tier that a node runs on must select a pair. A tier where every node has an
override runs nothing, so it needs no selection, builds no adapter and needs no
credential.

```toml
version = 10
review_independence = "shared"

[tiers.base]
vendor = "vertex"
model = "gemini-3.5-flash-lite"

[tiers.strong]
vendor = "anthropic"
model = "claude-opus-5-5"
```

<!-- every-vendor -->

Supported vendors are `vertex`, `anthropic`, `openai`, `bedrock`, `gemini`
and `openrouter`.

<!-- /every-vendor -->

Every one is reached through a single adapter (LiteLLM); there is no per-vendor
code path, and Gemini reaches Vertex the same way everything else does. The pair above is deliberately
mixed, because that is an ordinary configuration rather than an advanced one.

**A model identifier holds 1 to 128 characters.** Each character is a letter,
a digit or one of `.`, `_`, `:`, `/`, `@` and `-`, and the first is a letter or
a digit. The startup refuses another name before it applies the rules below.

**A Bedrock model identifier carries the family segment.** Claude on Bedrock is
`[<scope>.]anthropic.claude-<name>-<major>[-<minor>]`, with an optional date and
an optional `-v<n>[:<m>]` build tail — `anthropic.claude-opus-5`, or
`us.anthropic.claude-sonnet-4-5-20250929-v1:0`. The bare `claude-opus-5` is
refused there, because it is not an identifier AWS serves; the error names the
right spelling. Dated forms pass on Bedrock and are refused on `vertex` and
`anthropic`, and that difference is a property of the catalogues rather than a
special case: a date is refused where the vendor also serves the bare name as a
floating alias, and Bedrock serves none.

**An OpenRouter model identifier carries a vendor of its own.** OpenRouter is an
aggregator, so a model name has a slash in it — `anthropic/claude-opus-4.7` —
and the route becomes `openrouter/anthropic/claude-opus-4.7`. Write the whole
slug as the model. Claude there is
`<vendor>/claude-<name>-<major>[.<minor>]`, with a **dot** before the minor
version and an optional `:<variant>` tail such as `:thinking`. The bare
`claude-opus-5` is refused there, and so is the hyphenated
`anthropic/claude-opus-4-7`; the error names the right spelling.

**A `:batch` variant is refused on every vendor.** OpenRouter serves a name
such as `openai/gpt-6-luna-pro:batch` only through its batch API, and the
service calls the chat completions endpoint. Remove the variant and name the
model, for example `openai/gpt-6-luna-pro`. The Settings page does not suggest
these names.

OpenRouter may serve one slug from more than one upstream provider, so two runs
of one configuration can reach two backends. That does not stop an analysis. A
**Baseline** reads the upstream the record names for every node on the route
and carries it as a part of its identity: `evals/harness/baseline.py` refuses an
sweep whose record names no upstream or more than one, and names the Baseline
after route and upstream together otherwise.

It carries the pin beside the served name, because the two answer different
questions. The served name is the organisation that answered, and one
organisation serves several endpoints: a flex endpoint and a standard one were
measured 2.1x apart in price and 46% apart in latency, and both reported the
same organisation. The pin is what you chose, so the artifact records it per
tier and two endpoints of one provider name two Baselines.

It also stops an estimate. Those backends charge different rates — one slug
lists 1.0e-07 per input token and reaches an endpoint charging 1.04e-06 — so
the route has no one rate, and `evals/harness/prices.py` reports it as
`unpriced` rather than stating the cheapest endpoint as a price. OpenRouter
reports the charge of each call after it, so under the `direct` charge
arrangement the gate labels the estimate `charged`. Accept such a sweep with a
dollar amount, which caps the run, or with `unknown`, which runs with no cap. The measurement is
[`docs/research/openrouter-pricing.md`](../docs/research/openrouter-pricing.md).

An ARN is refused for every vendor. It hides which model answers, so a blessed
fingerprint would go on certifying a target somebody can repoint, and it carries
the account that owns the resource into a fingerprint and a report. For the
same reason, every vendor refuses a Bedrock agent (`agent/` and `agentcore/`), a
Vertex AI agent engine (`agent_engine/`), a Vertex AI endpoint by its number,
such as `openai/1234567890`, and an OpenRouter preset (`@preset/`). The `vertex`
row also refuses an endpoint name that holds `openai`, `gemma/` or `bge`, such as
`openai/my-endpoint`. It takes the gpt-oss models that Google serves, such as
`openai/gpt-oss-120b-maas`.

A router of OpenRouter is refused too, because it picks a model for each
request, so two reports under one name can come from two models. That is each
name with the author `openrouter`, such as `openrouter/auto` and
`openrouter/free`, each `<author>/auto`, such as `openai/auto`, and
`nvidia/switchyard`, `typesafe/jev-router` and `switchpoint/router`. Write the
full name of one model, such as `openai/gpt-5`. A fine-tuned OpenAI model
(`ft:`) is accepted, because its name stands for one model.

**A Gemini model has two vendors.** `vertex` reaches it through Vertex AI under
a platform identity. `gemini` reaches it through the Gemini Developer API under
an API key. They are two vendors and not two credential modes on one, because
LiteLLM dispatches `vertex_ai/` and `gemini/` to two providers, and the router
prefix is the vendor half of an Execution Identity. So the same model on the two
routes yields two fingerprints, and a fingerprint blessed on one never certifies
the other. A deployment may select both. The two routes differ in one
capability: LiteLLM passes `seed` to Vertex and refuses it for the Developer
API. Run the conformance command to see both rows.

**The mechanism is declared, and the material may be discovered.** A deployment
states which credential mode it uses for a vendor. Only then may that vendor's
SDK resolve an identity from its own chain. A stray `ANTHROPIC_API_KEY` in the
process environment still authenticates nothing.

The rule holds because `Vendor._require` raises before the adapter is built.
LiteLLM cannot be told to refuse its own credential chain, and no parameter
turns it off, so the refusal has to happen in the registry or not at all.

The registry holds which modes each vendor allows, so an unrepresentable pairing
like `vertex` + an API key cannot be written down:

<!-- every-vendor -->

| Vendor | Credential mode | Required environment |
| --- | --- | --- |
| `vertex` | `iam` | `KATRA_VERTEX_PROJECT`, `KATRA_VERTEX_LOCATION` |
| `anthropic` | `api_key` | `KATRA_ANTHROPIC_API_KEY_FILE` |
| `openai` | `api_key` | `KATRA_OPENAI_API_KEY_FILE` |
| `bedrock` | `api_key` | `KATRA_BEDROCK_API_KEY_FILE`, `KATRA_BEDROCK_REGION` |
| `bedrock` | `iam` | `KATRA_BEDROCK_REGION` |
| `gemini` | `api_key` | `KATRA_GEMINI_API_KEY_FILE` |
| `openrouter` | `api_key` | `KATRA_OPENROUTER_API_KEY_FILE` |

<!-- /every-vendor -->

Each variable that is not a key must match a pattern, or the tier does not
build. A region or a location, such as `KATRA_BEDROCK_REGION`, matches
`[a-z0-9-]{1,32}`. `KATRA_BEDROCK_REGION` must also name a region that the
installed AWS library (`botocore`) lists for Bedrock, so a region that AWS
opens later needs a newer image. An install with no AWS library does not check
the list. `KATRA_VERTEX_PROJECT` matches
`[a-z][a-z0-9-]{4,28}[a-z0-9]`, so the service refuses a domain-scoped project
such as `example.com:proj`.

`api_key` means the deployment passes the key. The service reads the key only
from the file that the `_FILE` variable above names. It refuses a key in the
environment variable without the `_FILE` suffix, such as
`KATRA_ANTHROPIC_API_KEY`, and a tier on that vendor does not build. An
environment variable passes to each child process and shows in
`/proc/<pid>/environ`, but a file can have mode `0400`. The service refuses a
key file that other users can read; see [File permissions](#file-permissions).

`iam` means **the platform supplies the identity**: the deployment passes
no credential material, and the vendor's SDK resolves one from the environment
this process runs in — a GKE Workload Identity binding, an attached service
account, or a credentials file that ADC's own chain finds. Neither variable in
the `vertex` row is a credential; both address the deployment.

You may still set `GOOGLE_APPLICATION_CREDENTIALS`, and ADC will use it. It is
not required, it is not named anywhere in the service, and the service never
reads it.

`bedrock` is the vendor that allows more than one mode, so a deployment that
selects it says which one. `model_tiers.toml` carries a `[credentials]` table
keyed by vendor, and the loader requires an entry:

```toml
[credentials]
bedrock = "api_key"    # or "iam"
```

`KATRA_MODEL_CREDENTIALS_BEDROCK` sets the same value from the environment,
and wins over the file — the same precedence a tier's own vendor and model
override carries.

A key for a single-mode vendor is an error, because it is not a choice. A
missing key for a multi-mode vendor is an error too, but only where a node runs
on that vendor: through a tier, or through an override. A vendor nobody calls
needs no identity, so a tier where every node has an override may name a
multi-mode vendor and declare nothing. Both rules read the same registry table
the check reads, so neither can drift from it.

### What a vendor charged

Most vendors answer with token counts and nothing else, and the cost of a run is
those counts multiplied by published rates. OpenRouter answers with the charge
itself, in a field LiteLLM asks for on every request.

What that figure means depends on an arrangement the response does not state.
Under a key issued by OpenRouter, the account pays OpenRouter for the whole
call, and the reported figure is what the call cost. Under a provider key of
your own, OpenRouter charges a routing fee of about a twentieth of its list
price and the upstream provider charges you directly — so the figure is the fee,
and the rest sits with a provider this service never asked.

So a deployment that selects such a vendor declares which arrangement it runs
under, in a `[charges]` table keyed by vendor:

```toml
[charges]
openrouter = "direct"    # or "own_upstream_key"
```

`KATRA_MODEL_CHARGES_OPENROUTER` sets the same value from the environment and
wins over the file.

Under `direct`, every node's record carries `reported_charge_usd` beside its
token counts. Under `own_upstream_key` it carries nothing, because a figure that
covers a twentieth of a call would read as the cost of the call. The token
counts are recorded either way.

The rules are the credential table's rules: a key for a vendor that reports no
charge is an error, a key for a vendor with one arrangement is an error, and a
missing key is an error only where a **bound** tier selects that vendor.

A gateway also names the organisation that served each call, and the report
records it per node as `served_upstream`. Nothing hashes it and nothing infers
it from your route — a direct vendor records none rather than its own name.

**The provider checks your declaration.** OpenRouter states `is_byok` in the
same response field it states the charge in. Where that flag disagrees with what
you declared, the run stops at the node that found out and the message names
this key. It costs one node's tokens, and it is the only moment the mismatch can
be seen — nothing before the first call knows which account the key belongs to.

The flag can contradict a declaration and never supplies one. A response that
states nothing leaves your declaration standing, which is what every vendor but
this one does.

### Which upstream serves a gateway route

A gateway picks the upstream per call. A deployment may pin the ones a request
may reach, in an `[upstreams]` table keyed by vendor:

```toml
[upstreams]
openrouter = ["openai"]
```

`KATRA_MODEL_UPSTREAMS_OPENROUTER` sets the same list from the environment as
comma-separated slugs, and wins over the file. The slugs are the gateway's own:
`openai`, `azure`, `amazon-bedrock/us-east-1`, and an endpoint variant takes a
tag, `openai/flex`. The request then carries the list with fallbacks off, so a
call the named upstreams cannot serve fails rather than landing elsewhere.

The table is optional. An analysis is an analysis whichever upstream answers.
What a pin buys is a **Baseline**: one is named after the single upstream the
record says served every node on the tier, so a sweep meant to be published
pins one. A key for a vendor that routes to one provider is an error, because
there is nothing to pin.

The sweep records the pin per tier, and the Baseline identity carries it. A
tier you leave unpinned records an empty list, which says the gateway chose;
that is a configuration of its own and not the same as a sweep that carries
no pin key.

Under `iam`, Katra passes an **empty** `api_key` rather than none at all.
That is not a detail: LiteLLM reads `AWS_BEARER_TOKEN_BEDROCK` out of the
process environment whenever no key is passed, authenticates with it and skips
request signing. AWS tooling sets that variable for its own reasons, so an
absent kwarg would let a credential this deployment never declared authenticate
a run. Stating the choice is what closes it.

**A Bedrock API key expires, and nothing here refreshes it.** AWS's short-term
Bedrock key lasts twelve hours, and LiteLLM never refreshes a bearer token, so
under `api_key` the operator rotates the key in `KATRA_BEDROCK_API_KEY_FILE`
before it expires. Under `iam` the problem does not arise, because boto3 refreshes the
identity it resolved. The service detects neither state, by decision: it holds
no schedule and a key that still works is indistinguishable here from one that
was renewed a minute ago.

**Bedrock needs its client library in the image.** Install it with
`pip install katra[bedrock]`, which adds `boto3`. Both credential
modes need it: LiteLLM's Converse handler resolves credentials through a bare
`import boto3` before anything reads a bearer token. A tier that selects
`bedrock` refuses to bind without it and names the extra; a deployment that
never selects `bedrock` never carries it.

Keys are read **only** from the files that these vendor-scoped variables name.
LiteLLM would otherwise pick a credential up from the process environment on
its own, and that pickup is deliberately unused, so a credential this deployment
did not declare cannot authenticate a run. The names it reads and this service does
not are `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`,
`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `OR_API_KEY` and
`AWS_BEARER_TOKEN_BEDROCK`. The last one is the sharpest: AWS tooling sets it
for its own reasons, and LiteLLM authenticates with it whenever no key is
passed, skipping SigV4 — so a token nobody chose would sign the run. Keys are
never logged, never in the report, and never in a fingerprint; errors name the
variable, never the key.

Two more names are LiteLLM's fallbacks for *addressing* rather than for a
credential, and the registry declines them too: `AWS_REGION_NAME` and
`AWS_PROFILE_NAME`. Neither is AWS's own conventional spelling, so a registry
that read them would honour a name nobody in this deployment chose.

`GOOGLE_APPLICATION_CREDENTIALS` is the one environment credential that **is**
honoured, and that is the point of `vertex`'s platform-identity mode rather
than an exception to the rule above. The mode passes no credential material and
lets ADC resolve whatever the platform supplies — a Workload Identity binding,
a metadata server, or that variable. The deployment still declares the
mechanism in config first; only then may the SDK discover the material.
LiteLLM reads `VERTEXAI_CREDENTIALS` before that chain when the service passes
no credential, and an empty credential does not stop that read. So a tier on
`vertex` does not build while that variable has a value, and the error names
the variable. Test connection then sends no request, and the log of the app
names the variable.

#### Vertex AI with a service account

On a server, run the `vertex` row as a service account, not as a gcloud user
login:

1. Make a service account for the service alone.
2. Give the account the Vertex AI User role (`roles/aiplatform.user`) on the
   project that `KATRA_VERTEX_PROJECT` names. Enable the Vertex AI API
   (`aiplatform.googleapis.com`) in that project.
3. Give the identity to the process:
   - On Cloud Run, on GKE with Workload Identity or on GCE, attach the account
     to the service. Set no key file. The metadata server gives the identity.
   - On a different server, download a JSON key of the account. Give the file
     permissions that only the service user can read, such as mode `0400`.
     Set `GOOGLE_APPLICATION_CREDENTIALS` to the path of the file.
4. Set `KATRA_VERTEX_PROJECT` and `KATRA_VERTEX_LOCATION`. Each call goes to
   the project that `KATRA_VERTEX_PROJECT` names, not to the project of the
   key file. An account of a different project works when it has the role in
   this project.
5. Do not set `VERTEXAI_CREDENTIALS`.
6. Press "Test connection" on the Vertex AI card of the Settings page. The test
   reads the same chain as a run.

A token of the account lasts one hour. LiteLLM keeps the credential for the
life of the process and gets a new token before each token expires. So a
job that runs for more than one hour needs no other setting.

The `gcs` object store in the `iam` mode and the `cloudsql` IAM token of a
database accept only the identity of the metadata server. A process that sets
`GOOGLE_APPLICATION_CREDENTIALS` cannot use either one. See
[The `gcs` object store](HTTP-API.md#the-gcs-object-store) and
[PostgreSQL](HTTP-API.md#postgresql).

**Pinning** means naming a model specifically enough that it won't quietly
change under you. The check is per model *family* and deliberately loose: it
rejects names that openly float and, where the vendor publishes a canonical
form, requires that shape. A name floats when it carries `latest`, `preview`,
`exp` or `experimental` as a **whole word** — a run of letters and digits, with
every other character a delimiter. So `codestral@latest` is refused, and
`amazon.titan-text-express-v1` is not: `express` merely begins with `exp`.

Gemini 2.5 and later ship no numbered builds, so there the bare name is the most
specific identifier available; the same is true of OpenAI's o-series.

OpenAI's `gpt-*` family is the one exception, and it is deliberate. That family
does publish dated snapshots, and a bare name such as `gpt-4o` is an alias to
one of them — today, `gpt-4o-2024-08-06`. The service still accepts the alias,
because OpenAI's response names the build that actually served rather than
echoing what you asked for. Your fingerprint therefore records the snapshot, and
if OpenAI ever points the alias at a different one, every fingerprint moves and
certification fails closed rather than passing quietly. Naming the snapshot
yourself is still the clearer choice, because then your config says which build
you meant. The reference pairs in [First-Run](First-Run.md) name the build for
that reason, and a check refuses any reference pair that names an alias.

**On OpenRouter that protection is not available, and you should know it before
you certify anything.** An OpenRouter slug such as `anthropic/claude-opus-4.7`
floats: it resolved to the build `anthropic/claude-4.7-opus-20260416` when it
was measured on 2026-09-11. OpenRouter does not offer the dated spelling as a
model you can select — the pinned cost map carries the floating slug alone — so
there is no more specific name to write. And the response echoes the slug you
asked for rather than naming the build, which is why the `openrouter` row reads
`served_trust = "requested_echo"`.

Put those two together: if OpenRouter repoints that slug at a different build,
**both halves of the fingerprint stay the same and certification keeps passing.**
That is the opposite of the OpenAI case above, where a moved alias moves every
fingerprint and fails closed. Nothing stops you running an analysis on
OpenRouter. Treat a blessed OpenRouter fingerprint as a weaker claim than the
same blessing on a direct route, and see
[`docs/research/openrouter-served-model.md`](../docs/research/openrouter-served-model.md)
for the measurement.

Claude is the family with a published form:

```text
claude-<name>-<major>[-<minor>]     e.g. claude-opus-5, claude-sonnet-4-6
```

The code applies that shape to every Claude model name, **whichever vendor you
name it under**. An OpenAI-compatible gateway can serve Claude, so the family
rule follows the family rather than the vendor: moving a tier between vendors
never changes which identifiers are legal. It does **not** enforce a
minimum Claude generation. Dated identifiers such as
`claude-sonnet-4-5-20250929` do not match the accepted shape, while a dateless
name that matches it is allowed to proceed to the capability checks. Passing
the name check does not prove that the provider still serves the model.

A loose rule is the right one for the rest because it runs against every
registered vendor's catalog at once. An allow list of numbered builds breaks each
time a vendor retires one. Claude's half matches a shape rather than
enumerating builds, so a model released
tomorrow already satisfies it. The name check is only a proxy either way.
Stronger evidence comes from the **served build read back from each response**,
when the provider supplies it, and recorded for that node execution, described
under
[Architecture → Provenance and certification](Architecture.md#provenance-and-certification).

### Node overrides

Each LLM node belongs to one tier, and the code fixes which. A node runs on its
tier's pair unless it has an override: its own `vendor` and `model`, in a
`[nodes."<node>"]` table of `model_tiers.toml`, in the variable pair of the
node, or on the Settings page.

```toml
[nodes."critic/stride"]
vendor = "openai"
model = "gpt-5.6-sol"
```

These keys can carry an override:

| Key | Node |
| --- | --- |
| `extract`, `repair`, `assert`, `capabilities` | the four shared nodes |
| `read_image` | the reading of an uploaded diagram image |
| `analyze/<framework>` | every lane of the framework |
| `critic/<framework>` | the framework's critic, and its re-ask |
| `analyze/<framework>/<lane>` | one lane that the package declares |

**The code decides which models read images.** `read_image` runs on the
`base` tier model, or on `[nodes."read_image"]` where it has one. That model
must read images (ADR 0166). `katra.model_gate.reads_images` decides: the
pinned LiteLLM map answers first, from its `supports_vision` flag. For a model
that the map does not mark, the vendor's own list of models answers, where
`IMAGE_MODEL_LISTS` has a reader for the vendor. OpenRouter's public list
names the input types of each model, so OpenRouter has a reader. The other
vendors have none, so the map alone answers for them. Both answers test image
input alone. The read sends no key, waits at most 5 seconds for each network
step, stops at the first chunk after 10 seconds or past 16 MB, and does not
run while `KATRA_OFFLINE` is set. A failed read logs its reason, the model
then reads no image, and no new read starts for 60 seconds. The Settings
refusal names the reason of the failed read.

Where the model reads no image, the Files page and the analysis form take no
image and say why, and the Settings page refuses a save. The Settings page
offers only the models that read images on the row of `read_image`. The build
checks the row offline: the request that LiteLLM gets for an image must hold
one `image_url` part with the PNG in a user message.

**`read_image` runs on the `base` tier.** A deployment that gives an override
to `extract`, `repair`, `assert` and `capabilities` still needs a `base` pair,
or an override of `read_image`. The loader names the nodes that need each tier
with no pair.

**`recritic/<framework>` takes no override.** The re-ask runs the critic's
judgement, so it always runs on its critic's model. An override on the critic
moves the re-ask with it. The loader refuses a `[nodes."recritic/<framework>"]`
table, and a key that names no LLM node.

**An override changes that node only.** Every other node stays on its tier. A
lane with no override of its own runs on the model of `analyze/<framework>`,
override or tier.

The loader applies each tier check to an override too: the model-name rule, the
credential mode and the charge arrangement of its vendor, and the upstream pin.
The build gates run once for each override, as they do for each tier.

**A variable pair sets an override.** Each node that can carry an override,
except a lane key, has a pair: `KATRA_MODEL_NODE_<NODE>_VENDOR` and
`KATRA_MODEL_NODE_<NODE>_MODEL`. `<NODE>` is the node key in capitals, with `_`
for `/`, so `critic/stride` gives `KATRA_MODEL_NODE_CRITIC_STRIDE_VENDOR` and
`KATRA_MODEL_NODE_CRITIC_STRIDE_MODEL`. The pair folds into the
`[nodes."<node>"]` table as a tier pair folds into its tier: the process
environment wins, then a row that the Settings page saved, then the file.
`_MODEL` alone changes the model of an override that the file sets, and
`_VENDOR` alone stops startup. A lane key has no variable, because the loader
cannot list the lanes of a package: set a lane override in the file. See
[ADR 0170](adr/0170-a-node-override-and-review-independence-are-deployment-settings.md).

**What the keys cost.** ASVS makes one lane call for each chapter of its
standard, and STRIDE makes one or more for each category. A job naming both
makes the calls of both. An operator who wants ASVS cheaper than STRIDE gives `analyze/asvs` an
override on a cheaper model.

`config/frameworks.toml` names which packages this install runs. Three sets have
to agree: what the code can spell, what this build carries, and what this
install selects. The first two agree at import; the third is checked when a
`Deployment` is constructed, and a name this build does not carry stops startup
rather than failing on the first job.

`KATRA_FRAMEWORKS_CARRIED` replaces the `carried` list of the file. Its value
is framework names separated by commas, with no spaces, for example
`KATRA_FRAMEWORKS_CARRIED=stride`. The loader refuses an empty value, a
space, an empty name, a name that occurs two times and a name that this build
does not know. Each refusal names the variable.

The list can also name a **View Framework**, such as `example_standard`. It is a
standard whose fixed rules katra computes on the report page, with no job and no model.
The shipped list names none. An administrator can add one on the Frameworks page. The
list needs at least one framework that a job can select. A View Framework whose folder
does not load does not stop the start: the log and the Frameworks page give the reason.
See [ADR 0189](adr/0189-a-view-framework-is-a-folder-whose-rules-compute-a-view.md).

### Add a standard of your own

1. Copy `frameworks/example_standard/` to `frameworks/<name>/`. Use lower-case letters,
   digits and `_` in the name.
2. Write the requirements in `framework.toml`, and a rule for each one that has a
   `subject` in `rules.rego`. The comments of the two files explain the format. The
   package of the rules is `katra.<name>`.
3. Add the name to `VIEW_NAMES` in `src/katra/view_frameworks.py`.
4. Turn the standard on, on the Frameworks page.

Where a rule gives more than one entry for a subject, katra keeps the strongest state
with its facts, and drops the weaker entries with their facts.

`framework.toml` holds 500 requirements or fewer, in 256 KiB. Its `level` is `"view"`,
and a file with no `level` has that one.

The format also has the level `"model-findings"`. No model reads the folder of a
standard, so katra loads no standard of this level. There, one requirement or more has a
table `[requirements.judge]`, and the limit of each title is 200 characters.

| Field of `judge` | What it says | Limit |
| --- | --- | --- |
| `asks` | What the requirement asks for. Necessary | 400 characters |
| `gap` | What a description says where the system does not meet it. Necessary | 300 |
| `not_gap` | What looks like a gap and is none | 300 |
| `excluded` | When the requirement does not apply | 200 |

### A lane on its own model

A lane runs on the model of `analyze/<framework>` unless it has an override of
its own, `analyze/<framework>/<lane>`. Use a lane override when one model
refuses one lane: for example, a strong model that stops the
denial-of-service lane at its content filter and runs the other lanes well.

```toml
[tiers.strong]
vendor = "anthropic"
model = "claude-opus-5-5"

[nodes."analyze/stride/denial-of-service"]
vendor = "anthropic"
model = "claude-sonnet-5"
```

The loader refuses a lane key under a framework this build does not carry, and
the package check refuses a lane that the package does not declare. Under
`distinct_model` or `distinct_source_vendor`, each lane override must sit apart
from its framework's critic, as `analyze/<framework>` must.

### Sampling

`config/sampling.toml` (`version = 6`) pins decoding parameters **per tier**, in
`[tiers.base]` and `[tiers.strong]` tables. A node with a model override may
carry its own block, `[nodes."<node>"]`: another vendor can need other values.
An override with no block uses its tier's block, and an empty block gives the
default of each field. A block for a node with no model override stops startup.
The re-ask uses its critic's block. The eval harness and production read this same file, on
purpose: grading a configuration you don't actually ship is how a test suite
stays green while production quietly drifts.

The file lists **every** decoding parameter the surface admits, each either
pinned or left as a *commented* line explaining why. An omitted key is a typo the
loader rejects, never a silent fallback.

| Param | Shipped state | Notes |
| --- | --- | --- |
| `temperature` | **unset** | No value is legal on every model: Claude 4.7+ rejects the parameter, and OpenAI's reasoning families take only their own default of `1`. Set one per tier if you want a stated value — see below. |
| `max_output_tokens` | **unset** | The service never leaves the cap to the vendor. A tier that sets none gets the target of its tier, or its model's output ceiling where that is lower. `read_image` has a target of its own — see below. |
| `candidate_count` | pinned `1` | Reserved; the loader **rejects any value ≠ 1**. |
| `constrain_output` | pinned `true` | Send this tier's node schema to the provider. Set `false` where the provider's schema compiler won't take it — see below. |
| `structured_output` | pinned `auto` | How the schema travels: native output, or a forced tool call. See [How a tier sends its schema](#how-a-tier-sends-its-schema). |
| `top_p`, `presence_penalty`, `frequency_penalty` | **unset** | No verified per-tier constant to pin. |
| `seed` | **unset** | Buys consistency, not reproducibility — and Anthropic does not accept it at all. |
| `thinking` | **unset** | Leaves the model's own preset. |

`thinking` is a uniform `"low"` / `"medium"` / `"high"` enum. It reaches every
registered vendor, which is why no tier has its own legal range: LiteLLM
maps it to adaptive `thinking` plus `output_config.effort` on Anthropic,
`thinkingConfig` on Gemini, and passes it through on OpenAI o-series. `"auto"`
and `"off"` are **not** accepted —
`"auto"` raises on two vendors, and `"off"` is worse than unportable, since
Gemini accepts it at build time and then fails the request.

**The service chooses `max_output_tokens` where a tier sets none.** The cap is
the target of the tier, or the output ceiling of the tier's model where that is
lower. The targets are 49,152 for `base`, 65,536 for `strong` and
16,384 for `read_image`. They are in `katra.sampling.OUTPUT_TARGETS`. Where the
model map states no ceiling for the model, such as a model that is newer than
the map, the tier gets its target. An override with no `max_output_tokens`
gets the target of its node, or of its node's tier where the node has no
target, and the ceiling of the override's model. A value that you set stays as
you set it. The service never sends a request with no cap, because Anthropic
derives a 5,120 to 8,192 cap when the request states none.

| Model | `base` cap | `strong` cap |
| --- | --- | --- |
| `gemini-3.8-flash` (ceiling 65,536) | 49,152 | 65,536 |
| `claude-opus-5-5` (ceiling 128,000) | 49,152 | 65,536 |
| `gpt-4.1` (ceiling 32,768) | 32,768 | 32,768 |
| `gpt-4o` (ceiling 16,384) | 16,384 | 16,384 |

Where no block sets the cap of `read_image`, it sends the lower of its own
target and the ceiling of its model, on the `base` tier and on an override. An
image upload reserves the cap of `read_image` in the token window of the
account once for the first call and once for each schema re-ask. A small target
lets the window take more uploads. A value that the `base` block or the block
of `[nodes."read_image"]` sets stays as you set it.

Where the cap of a tier or an override is the ceiling of its model, below the
target, "Test connection" on the Settings page warns that a large description can
stop with `truncated` on this model. A cap that you set gives no warning.

The targets hold large outputs. On case 01, `extract` used 4,292 output
tokens for six elements, and the STRIDE critic used 28,916. Each count holds
the reasoning tokens. A source
that names more elements needs more. Reasoning tokens count against the same
cap.

That matters more than a bound usually does, because **truncation at the cap is
silent**. A completion cut off mid-generation comes back with no text part, so
the node writes no output key, no validator sees anything malformed, and the
next deterministic node fails to bind its parameter. A large cap is
what prevents that; the graph routing a missing critic ruling into its re-ask is
what makes it legible when it happens anyway.

A tier that sets a value above what its model will serve **fails the build**: every
provider accepts `max_output_tokens`, so the supported-param gate cannot see an
over-ceiling value and the serving model rejects it at request time instead. The
ceiling is read from the pinned model map per `(vendor, model)` — 16,384 on
`gpt-4o`, 128,000 on `claude-opus-4-6` and `claude-opus-5-5`, 65,535 on
`gemini-2.5-pro` through `vertex` and 65,536 through `gemini` — and a model the
map does not know is not gated.

> **`top_k` is not a setting.** A file that sets it fails at startup with
> `not overridable`. It is the one parameter the build-time check provably
> cannot cover — LiteLLM re-injects
> it into the request *after* validation — so a wrong value would be silent while
> the fingerprint attested to it.

Parameters that break the structured-output contract are **never** in the file
and never overridable: `response_schema` (the SDK *raises*), `response_mime_type`
(silently discarded), and `stop_sequences` (would truncate mid-token).

The service sets no `http_options` either. `timeout_ms` reaches the provider
library as its own parameter, because `http_options.timeout` changes unit on
the way. See
[Resilience](#resilience).

### The startup parameter check

Vendors do not accept the same decoding parameters. At startup, every tier's
`(vendor, model, sampling)` combination is run through the provider library's
own check, so **an unsupported parameter stops startup rather than failing the
first request** — otherwise it would raise partway through a job, after earlier
nodes had already been paid for. For example:

- `seed` on Anthropic, or on Vertex-hosted Claude, is a startup error — but the
  same `seed` on Vertex-hosted Gemini is fine.
- `temperature = 0.0` on an OpenAI o-series model is a startup error, because
  o-series models constrain temperature to exactly `1`.

The check asks the library itself rather than consulting a table this repo
maintains, so it cannot drift away from the behaviour that actually fires at
request time. The library's model data is read from the installed copy, so the
answer never depends on a network fetch during startup.

**Its one blind spot, and the check that covers it.** Asking the library means
inheriting the limits of the library's model data: a model released after the
pinned copy is unknown to it and falls back to the provider's *base* config,
where anything the provider generally accepts passes. That is usually harmless
— it is a name check, not an existence check — but one case is not.
**Claude 4.7 and later** take no `temperature`: only the model's own default
is accepted, and a request carrying the parameter is rejected. A tier that
states a temperature on a Claude newer than the pinned library would sail
through startup and die on the first node of a paid job.

So a second startup check runs beside the first: a tier on Claude 4.7 or later
with `temperature` set is a startup error naming the tier and both knobs that
hold the value. Three deliberate limits on it:

- **It gates the parameter, never the model.** The shipped sampling states no
  temperature, so this check has nothing to fire on until a deployment sets
  one. Every Claude generation runs here; what a generation decides is which
  parameters it accepts.
- It keys on the **model**, not the vendor. Vertex-hosted Claude is the same
  model under the same rule, and `vendor = "vertex"` must not be a way around
  it.
- The floor is **4.7, not 4.6**. Claude 4.6 still accepts `temperature`, so a
  stated value survives there rather than being swept up by a vendor-wide ban.

Unset the parameter for that tier and the model runs on its own default, which
is the only value these generations serve. This is a floor, not a support
table: when the pinned library's model data catches up, the first check
starts catching the same case and this one becomes redundant rather than
contradictory.

### How a tier sends its schema

Every LLM node in the graph binds an output schema. Every vendor gets the same
ladder of formats, best first (ADR 0058):

| Rung | How the schema travels |
| --- | --- |
| `native` | In the provider's own structured-output field. The provider constrains the model's output, so the response matches the schema. |
| `forced_tool` | As the parameters of one tool, `submit_answer`, and the request forces the call. The service reads the call's arguments as the node's answer. |
| `offered_tool` | The same tool, offered without force, so the model chooses to call it. |
| `prompt` | Stated in the request text, after an instruction to answer with JSON only. The service removes one fence around the whole answer. |
| `unconstrained` | Not sent. A tier that sets `constrain_output = false` has this rung alone, and the model answers without a schema. |

Below `native`, the model usually follows the schema, but nothing makes it.

On each rung that sends the schema, the schema marks each top-level property
as required, also a property with a default. So a model cannot leave out a
list such as `data_flows`, but it can send an empty list. The validation of
each node does not change: an answer or a stored model without a top-level key
still loads.

At startup, the service asks the installed library which rungs each
`(vendor, model)` supports, and removes the others. `forced_tool` is also
removed where the tier sets `thinking`, because Anthropic refuses a forced tool
together with extended thinking. `prompt` takes every model.

`structured_output` chooses which rungs a tier allows:

| Value | Rungs |
| --- | --- |
| `auto` (shipped) | Every rung the pair supports. No pair is refused for how it carries a schema. |
| `native` | `native` alone. A pair without it is a startup error that names the tier. |
| `tool` | `forced_tool` and `offered_tool`. Use it for a model that the library marks native and the provider refuses, such as Claude 5 on Bedrock (the AWS model cards list structured outputs as unsupported there). A pair that takes no tool call is a startup error. |

**A refusal at run time moves the tier down one rung.** When the provider
refuses how the schema was sent, the service sends the same request again on
the next rung. The tier then stays there for the life of the process, because
most refusals are a property of the pair. Anthropic's "the compiled grammar is
too large" is a property of one schema, so only that schema moves down, and
the tier's other nodes keep their rung (`ladder.REFUSAL_SCOPE`). The rules in `ladder.SCHEMA_REFUSALS`
recognise a refusal: a 400 that names a field which carries the schema
(`response_format`, `output_format`, `outputConfig`, `response_schema`),
Anthropic's "the compiled grammar is too large", a refused forced tool, a model
that takes no tools, and OpenRouter's 404 "no endpoints found", except where its
text names the data policy of the account or a model with no provider. An input
that is too large for the model is not such a refusal, also where the answer
names `response_format`. No rule was confirmed by a live call. The node records
the rule's name in `nodes[].schema_fallback`, and never the provider's message.
Any other error, and a refusal on the last rung, still fails the call.

**Every rung below `native` relies on the schema re-ask.** An answer that fails
its schema goes back to the same model once, with the validation errors. A
second failure still fails the node. On `claude-haiku-4-5` with no thinking,
a finished forced-tool run matched the native rung's report quality, and the
critic needed the re-ask more often (`QA-2026-10-21-02`, #1413). The offered
tool is not measured. The `prompt` rung is the weakest. It sends the format the
`constrain_output = false` measurement below found fenced and incomplete, but
it states the schema in the prompt, strips a fence and relies on the re-ask.

**A tool call that wraps its answer in a lone `answer` key is unwrapped.**
`claude-sonnet-5` on the forced tool writes the extraction and the repair as
`{"answer": {...}}`, and it repeats the wrapper on the re-ask
(`QA-2026-10-23-01`). Where the node's schema has no `answer` field and the
value is an object, the executor reads that object as the answer. The node
records `nodes[].answer_unwrapped`. The schema check then reads the object as
it reads any other answer.

The ladder is decided as a **call**, not a table: the check asks the installed
library what it would send for this pair. Under the
pinned library, the same Claude generation can be native on one vendor and
emulated on another, so a rule keyed on the model alone would be wrong.

"Is a schema honoured at all" is a **different and weaker question**, and
litellm's own `supports_response_schema` answers yes for models on both paths.
It answers `False` for a map entry that simply says nothing, so nothing in this
service reads it directly.

Under `auto`, the ladder follows from the vendor, the model and the installed
library, which the fingerprint already hashes, so `auto` does not move a blessed
identity. An explicit `native` or `tool` enters the fingerprint.

**The check is scoped to tiers that send a schema.** A tier running
`constrain_output = false` sends none, so how its provider *would* have
constrained one is not a fact about anything that happens, and checking it there
would reject a configuration on the strength of a request it never makes.

### When the provider won't take the schema at all

The check above asks *how* a provider constrains output. It cannot ask whether
that provider's schema compiler will accept **this** schema. Anthropic rejects
`SystemModel`'s with *"the compiled grammar is too large"* — a limit on the
schema, not on structured output as such, and an unpublished one, so nothing
computes it at build time.

That is what `constrain_output` is for. Set it `false` on the affected tier and
the schema stops going on the wire. It is **per tier, not per vendor**, because
it is not a fact about the vendor: the same provider takes a smaller schema
happily, and the same schema goes to another provider fine.

**Setting it `false` is not currently a working configuration.** Measured live against
`claude-sonnet-4-6` with the extraction schema suppressed, that is not what
happens: the model fences its JSON in a ```` ```json ```` block, which ADK hands
to validation unstripped so it fails before anything reads the content, and it
omits required fields (every `trust_boundaries[*].kind`). `repair` sits on the
same tier and is equally unconstrained, so the repair loop fails the same way
and the job dies.

The field is kept because the *mechanism* is right — the schema genuinely stops
going on the wire — but a tier that turns it off needs the graph to tolerate a
fenced response first. Where a provider will not compile a schema, an `auto`
tier moves down its ladder at run time: the lower rungs still send the schema,
as a tool's parameters or in the request text, so the model still reads it.
Whether a provider accepts a large schema as tool parameters is not measured
yet. A smaller schema remains the other answer.

Every LLM node carries a schema the adapter can convert, so this setting is the
only thing deciding whether one is sent. ADK cannot convert a bare `list[...]`
schema and sends none for it, so every list-shaped answer is a wrapper model,
and a test asserts every node's schema survives the conversion.

It enters the execution identity, so a sweep measured with constrained output
does not certify a run made without it. It is deliberately **not** promotable: a
sweep tunes decoding values, and this is a deployment's answer about its
provider.

### Review independence

How far each framework's critic must sit from the analysis it checks. Required,
with **no default**: inheriting `shared` is how an install that meant to review
itself independently ends up not doing so, and reporting nothing unusual.

| Value | What it requires |
| --- | --- |
| `shared` | Nothing. Criticism may run on the very model it checks. |
| `distinct_model` | Every framework's critic runs a different model from its own analysis. |
| `distinct_source_vendor` | Every framework's critic runs a model from a different source vendor: the company that made the model. |

**A label is not the thing it names.** An aggregator's vendor key says nothing
about which model answered, so each policy reads the model ID.

`distinct_model` compares the model identifiers with any gateway segment
stripped, so `openai/gpt-5.6` through OpenRouter and `gpt-5.6` direct are one
model and not two. A family a vendor spells its own way is still two —
Bedrock's `anthropic.claude-opus-5` beside `claude-opus-5` — because nothing
here holds a cross-vendor identity for a build.

`distinct_source_vendor` compares the source vendor of each model. The vendor
that serves the model does not matter. Each vendor row states how to read the
source vendor:

| Vendor | Source vendor |
| --- | --- |
| `anthropic` | Anthropic |
| `openai` | OpenAI |
| `gemini` | Google |
| `vertex` | From the model ID: `claude-…` is Anthropic, `gemini-…` is Google |
| `bedrock` | From the segment after an optional scope: `us.anthropic.…` is Anthropic, `amazon.…` is Amazon |
| `openrouter` | From the segment before the slash: `anthropic/…` is Anthropic, `meta-llama/…` is Meta |

So `anthropic/claude-opus-4.7` through `openrouter` and `claude-opus-5` on
`vertex` are both Anthropic models, and the policy refuses the pair. A model ID
whose source vendor the row cannot read is a load error that names the route.

**None of these makes a review more accurate.** Independence bounds *correlated*
failure — an analysis and a critic on one model share that model's blind spots,
so the critic improves consistency and cannot notice what the model does not
know. It does not make a second opinion a better one, and no measurement in this
repository says a second source vendor finds more. Choose it as a risk control, and
weigh it against a second credential, a second quota and a dearer job.

Asking for more than `shared` while `critic/<framework>` runs on the same model
as `analyze/<framework>` or one of its lane overrides is a **load-time error
naming the framework**, not a warning on the report. Each side is the node's
effective model: its override, or else its tier's pair. A deployment that asked for an independent reviewer and did not
get one has a configuration to fix, not a run to annotate — annotating it would
put the finding in an artifact somebody already paid for.

`KATRA_MODEL_REVIEW_INDEPENDENCE` sets the policy over the file, and the
Settings page changes it. To get an independent reviewer, give each
framework's critic an override with a different selection, in the file, in the
variable pair of the critic or on the Settings page:

```toml
review_independence = "distinct_source_vendor"

[nodes."critic/asvs"]
vendor = "anthropic"
model = "claude-opus-5-5"

[nodes."critic/stride"]
vendor = "anthropic"
model = "claude-opus-5-5"
```

The re-ask follows its critic, so the two move together. An override with the
analysis's own pair is not independence and is refused: the check reads the
selection, never the binding's name.

Every report states the policy in `execution.review_independence`, so a reader
of a `shared` run sees the review was same-domain rather than inferring it from
two node rows naming one model.

### Provider capabilities

Providers legitimately differ, and the service reports the difference rather
than smoothing it over. To see what a pair supports before selecting it — no
credentials, no network:

```sh
uv run python -m katra.conformance
```

Every cell is one of three words, and the third one is the point:

| | meaning |
| --- | --- |
| `supported` | the provider accepts it, and the pinned model map is what says so |
| `unsupported` | the provider rejects it |
| `unknown` | the pinned model map has no entry for this model — nothing here knows |

`unknown` is not a polite `unsupported`. LiteLLM answers for a model it has never
heard of out of the provider's *base* config, which is frequently right and is
not a fact about that model; reporting the fallback as though it were checked is
how an open-world gap becomes a false assurance. A pair that reports `unknown`
still binds — refusing to run a model the map has not caught up with would be
worse — but nothing has verified it.

Differences the matrix shows today, none of them defects:

- `seed` is accepted on Vertex-hosted Gemini and on OpenAI, and rejected by
  Anthropic — including Vertex-hosted Claude, since the constraint belongs to the
  model rather than the host.
- `reasoning_effort` reaches Gemini, Claude and the OpenAI reasoning models, and
  is rejected by `gpt-4o`.
- Output ceilings differ by roughly eight times across the profiled pairs
  (16,384 on `gpt-4o`; 128,000 on `gpt-5.6` and `claude-opus-5-5`).

None of these fails conformance. What conformance requires is that the
*application* behaves identically given the same capability: the same
build-time refusal naming the same tier, the same fingerprint rule, the same
report schema. Capability parity is not a goal — the issue that introduced this
matrix lists "force all providers to expose identical sampling controls" as an
explicit non-goal.

The suite behind it is `tests/test_conformance.py`, which runs in the offline
lane on every pull request that changes more than research records, for every
registered vendor equally. It proves what each
provider *would be asked for*. It is not evidence that any vendor has served a
request; that is the smoke below.

### Checking that a provider actually serves the graph

The matrix costs nothing and proves nothing about a live provider. This does the
opposite — it needs credentials, and it is the only thing here that shows a
vendor answering:

```sh
uv run python -m katra.smoke
```

One small system, once, through the shipped graph, on whichever pair your tiers
select. The input is short, and the number of model calls follows the lanes of
the packages that it runs. It runs on a developer machine and not in CI, because
it holds live provider credentials and each model call costs money. In this
repository, a run needs an amount from the maintainer. It reports eight answers:

| | |
| --- | --- |
| model binding | each node reached the provider its tier selects |
| structured extraction | a model came back and cleared the validity gate |
| analyst structured output | every lane of every framework parsed |
| critic structured output | the ruling parsed and reached the report |
| sampling parameter validation | the provider accepted this tier's params |
| served-model capture | what actually answered, where the provider said |
| execution fingerprint generation | the Execution Identity that implies |
| provenance generation | the record is complete and recomputes from itself |

Cells read `passed`, `failed` or `unknown`, and `unknown` means the *provider*
left the question unanswered — a response carrying no served build has no
identity to hash. That does not fail the run: the application did the right
thing with what it was given. A failure is the application's, never the model's;
nothing here scores threat-model quality, which is `evals/`'s job and is expected
to differ between vendors.

The offline suite in CI reports the smoke as **unexercised** in its job summary,
so a green check list never implies that a provider was tried.

### Resilience

`attempts = 3`, `timeout_ms = 300000`, `max_source_bytes = 102400`,
`max_sources = 10`, `max_owner_files = 100`, `max_controls = 50`,
`job_deadline_ms = 900000`, `wave_allowance_ms = 120000`,
`retry_budget_ratio = 0.1`,
`max_active_jobs = 3`, `install_running_jobs = 10`,
`budget_window_seconds = 3600`,
`max_jobs_per_window = 30`, `max_tokens_per_window = 20000000`,
`global_max_tokens_per_window = 100000000`, and a `[bounds_by_upstream]` table
whose one row gives `openai/flex` a `timeout_ms` and a `job_deadline_ms` of
`1800000` each (`version = 13`). On library
defaults the LLM nodes never retry and never time out, so a single 429 kills a
paid-for job; two more bound what one job may carry, the deadline bounds how
long one may run, and the ceiling bounds how many one caller may run at once.
Unlike sampling, all of them **are** environment-overridable —
none can move an eval score, because retry and timeout change how hard
the service tries, the input bounds and the ceiling decide only whether a
submission is accepted at all, and the deadline only whether an answer arrives
in time.

`max_active_jobs` is the first of the bounds here that is per **caller** rather
than per job, and the others are why it has to exist: a caller who respects every one of
them and simply keeps submitting is inside the contract while spending the
deployment's whole provider quota. Each accepted job fans out one lane
agent per lane of every framework it runs, in parallel on the `strong` tier.
A lane with target batches makes one request for each batch, and one job holds
at most `katra.frameworks.widest_fan_out()` of these calls at once: the lanes of
every carried framework. So one caller can hold `max_active_jobs` times that
number of concurrent `strong`-tier requests. Redo that arithmetic before you
raise the ceiling or carry another framework. A per-minute quota can see more
requests, because the batches that wait can start in the same minute.
A submission past
the ceiling is refused with `429`, never queued: a queued job holds the caller's
place in the quota anyway, so only a refusal sheds load. It counts jobs **in
flight** (`queued` plus `running`), not submissions per interval, so it is
self-clearing — finishing a job is what buys the next one, and it needs no
window, no timer and no state the job store does not already hold. The
ceiling counts the jobs of one account from the web app and from `/v1`
together. A **Limit Override** on an account replaces it for that account.

#### The install limit

`install_running_jobs` limits how many jobs of every account run at one time,
10 by default (ADR 0142). The admission checks the account's limits first and
refuses a job over them. A job that passes them while every place is held is
stored as `queued` and waits. The places are for the whole install, and
the jobs start in the order of submission across the web app and `/v1`. A
new job waits while the running jobs and the waiting jobs of both apps fill
every place. A free place goes to the oldest waiting job of both apps. Only
the app that submitted a job continues it at a pause or stops it, so each app
starts only its own jobs. Each app claims a free place at its start, every 5
seconds, and at once when one of its own jobs ends. Where the oldest waiting
job is of the other app, the claim starts nothing, and the other app starts
the job at its next claim. Where the other app does not start the job in 15
seconds, for example because that app does not run, the claim passes over
the job and starts the oldest job of its own app. The pass-over lasts 15
seconds. Then the next free place goes to that job for up to 15 seconds
again, so the job starts soon after its app runs again. So a free place can
stay empty for up to 15 seconds, and up to one claim interval of 5 seconds
more, at a time. While the other app does not run, this wait comes back after
each pass-over. With short jobs, a place can be empty for about half of the
time. The cost continues while the job of the stopped app is queued. To end
it, the job must start, fail or leave the queue: start the other app, or
disable the account of the job, because a disable fails each queued job of
the account. The two periods of 15 seconds are in the memory of each app, and
a restart starts them again. The job deadline starts when the job takes its
place, so the wait does not count. A queued job survives a restart. The
global token bound below refuses a job and never queues it. The page shows a
queued job as waiting for a free place, and it names no other account.

The ceiling is exactly **as shared as the job store is**, which is why it is
enforced through `JobStore.reserve` rather than out of process memory. Behind
two instances of the per-instance `memory` store, each instance enforces the
number and the effective ceiling is the sum — the same defect `KATRA_JOB_STORE`
[fails closed](HTTP-API.md#job-storage) over. Size it against one instance's share, or
register a shared store and get a shared ceiling with no config change. Where
the edge (a load balancer or API gateway) already enforces a per-caller quota,
this is the backstop behind it, not a duplicate of it. See
[ADR 0007](adr/0007-per-caller-concurrency-ceiling.md).

#### The per-window budgets

A ceiling bounds how many jobs run **at once** and is self-clearing, which is
exactly why it bounds no spend: a caller who submits serially stays inside any
ceiling forever while running an unbounded number of paid jobs. Three
further bounds close that over a rolling window:

| Knob | What it bounds |
| --- | --- |
| `budget_window_seconds` | The width of the window all three are measured over. Rolling, not aligned to a clock boundary — a fixed hourly window lets a caller spend a full allowance at 10:59 and another at 11:00. |
| `max_jobs_per_window` | Jobs one owner may **start** per window, whether or not they finished. The rate the ceiling is not. |
| `max_tokens_per_window` | Tokens one owner may commit per window. One very large submission can cost more than a window's whole count of small ones, and a count admits it. |
| `global_max_tokens_per_window` | The same across **every** owner. Not the sum of theirs — this is the provider quota's share, which a deployment with ten owners divides rather than multiplies. |

**Tokens, not currency.** A price is vendor data with an expiry date. `evals/`
carries a price table because a sweep reports what it *spent* and can be
re-priced when the table moves; a gate that refuses a submission cannot be
re-priced after it has refused one. Convert to your own currency once, at the
knob, where you can see the rate you used — and set the provider's own spend
limit as the backstop behind both.

A job **reserves** an estimate at admission: one token per two bytes of its
rendered sources, times every model call its framework selection implies, plus
the instruction bytes of each model node of its graph. The call count comes
from the package registry, so a framework added later moves it with no edit.
The rendered sources hold the reading of each diagram, so a diagram reserves
what Mermaid's reading of it adds (ADR 0156). A byte is the one unit a caller
cannot shrink: a word count would read whitespace-free text as a handful of
tokens. The two bytes for each token are below every prompt that the corpus
measures (ADR 0156). The reservation is **replaced** by the measured usage the
moment the job reaches a terminal state, so a job that reserved a lot and cost
little frees the difference immediately. The measurement is each node's
reported usage, plus its prompt tokens once more for every failed attempt: a
failed attempt sends the prompt and reports nothing, so `nodes[].attempts` and
`nodes[].reasks` are what the settlement charges it from. A schema re-ask is
not a failed attempt, because its answer is metered.

The admission also refuses a job, with `422`, where a diagram's reading is
larger than a multiple of the diagram, or where a prompt is larger than the
input limit of its model. The multiple comes from the smallest context window
of the job's models and from `max_source_bytes`, so a lower `max_source_bytes`
gives a small context window a larger multiple. ADR 0156 has the arithmetic.

A job that nothing measured keeps its reservation. A completed job is settled
from its report. A rejected job is settled from the nodes that ran before the
validity gate refused their output. A job that failed part-way through the graph
returns no measurement at all, so its reservation stands.

This matters because a failed job has already paid for every model call it
reached. If its reservation were freed, a caller could submit work that outruns
the deadline, spend on each attempt, and see an empty window afterwards. The
reservation over-counts such a job. The window clears it when the window rolls.

A window's total is a scan over the records rather than a maintained counter, so
a job cannot be counted twice and a total cannot fall below zero however a job
ended — the same choice, for the same reason, as the concurrency count.

Every refusal is a `429` naming what clears it, and a global refusal names no
other caller: the deployment-wide figure goes to the operator's log. Sizing:
`max_jobs_per_window = 30` is ten times the ceiling, which is the shape of the
pair — the ceiling decides how much runs together, the rate decides how often.
Size the token budgets against **your** provider quota and the framework
selections you offer, never against the shipped numbers.

The connect phase of each request, with the name lookup, has its own limit of
10 seconds, apart from `timeout_ms`. A server that cannot connect to the vendor
then fails in seconds, with the failure kind `network`, and not after the full
`timeout_ms`. The limit is a constant in `katra.connect_limit` and not a key of
this file. See
[Troubleshooting](Troubleshooting.md#a-call-fails-at-once-with-network).

`job_deadline_ms` is the only bound on a **job as a whole**, and the per-call
knobs cannot substitute for it. `timeout_ms` bounds one request at 300 s,
`attempts` allows 3 of them per node, and the graph runs seven LLM stages in
series on its longest path — 105 minutes, with every individual bound respected
the whole way. The product moves whenever any factor does, and only a deadline
states the answer directly. 900 s is a **backstop, not an
SLO**: one observed clean run is ~119 s, the longest legitimate path with a
repair pass and a critic re-ask is ~200 s, and one transient retry on the
slowest node puts it near 260 s. It fires on runs that are wedged, not merely
slow. Turn it *down* to shed load mid-incident — a job killed at the deadline
costs only what it had already spent, while one that hangs holds a worker.

`job_deadline_ms` covers one wave of calls for each stage. A job holds
`widest_fan_out()` places, so a stage of many batch calls runs in several
waves: the sections of `extract`, the section calls of `assert`, the target
batches of the lanes and the critic batches. The deadline of a job adds
`wave_allowance_ms` for each wave beyond one in each stage (ADR 0174). The
admission sets it from the plan of the job, and the run sets it again from
the model once the gate passes it, never later than it is. A job pinned to an
upstream with a row in `[bounds_by_upstream]` scales the allowance by that
row's `job_deadline_ms` over the base. The job record and the log hold it.
The 120 s value is not measured.

A job that exceeds it becomes `failed` with a message that says so, rather than
the generic internal-error text: the deadline is a fact about this deployment's
configuration, not a detail of how the pipeline is built, and "internal error"
would send a caller straight back to retry an identical submission against an
identical bound. The nodes that had completed go to the log, never to the
caller — that is the evidence for sizing `timeout_ms`, which is still oversized
against measured latency but needs a p99 across real submissions rather than a
single trace.

**A request pinned to a slow upstream reads its own bounds.** The
`[bounds_by_upstream]` table is keyed by the gateway's slug for an upstream, and
each row states a `timeout_ms` and a `job_deadline_ms`, each in the same range
as the base value. A row is read only where
a tier's `[upstreams]` pin in the tiers file names its key. The timeout applies
to that tier's requests, and the deadline to every job of a deployment that
pins the upstream on any bound tier, because a slow upstream is slow for the
job as well as for the call. Where pins name several rows, the largest row is
the bound for each duration. Every other request and job reads `timeout_ms`
and `job_deadline_ms`. OpenAI's flex tier serves the same weights at half the
price and slower, and its guide asks for a timeout above ten minutes, so the
shipped row states thirty minutes for both. Edit the row for another bound. A
row states both bounds or is refused, so a long request is never cut by a
shorter deadline the row did not raise. `KATRA_TIMEOUT_MS` and
`KATRA_JOB_DEADLINE_MS` set the base values alone and never a row.

`attempts` is a **total** count: the request count per node. On the
OpenAI/Azure path LiteLLM sets the provider SDK's own `max_retries` from the
retry count it is given, so a library retry layer would retry each attempt at
the SDK level too. The worst case per node would be `2 * attempts - 1`
requests for each lane agent, and the lane agents run in parallel. A
`max_retries` on the adapter does not
prevent it, because the retry count LiteLLM is given overwrites it.

So the library's retry layer is **off** (`num_retries = 0`, one request per call)
and the loop runs a level up, above the provider seam, where it can be bounded.
`katra.retry` holds the rules it decides from and
`katra.provider` holds the loop. Two things become possible there
that could not exist below the adapter:

- **A shared budget.** `retry_budget_ratio` is one process-wide token bucket: a
  retry costs a token, a successful request credits that ratio of one. Retries are
  capped at a share of *working traffic* rather than at a count per node — and a
  count per node is precisely the wrong response to a provider-wide failure,
  since it hands every node its full allowance regardless of what the other
  lanes are seeing. Correlated failure empties the bucket once for everyone and the
  service stops retrying; an isolated failure finds it full and is retried.
- **Decorrelated timing.** Lane agents that start together fail together, and
  on any fixed curve retry together, reconverging on the quota they just
  tripped. Retries use full jitter — a uniform draw across the whole interval,
  not a delay with noise added — and a provider's `Retry-After` overrides the
  curve whenever one is sent, up to a pinned 60-second ceiling — one whole
  per-minute window, which is what every limit that sends the header and clears
  on its own is measured over. A provider that asks for longer than that has
  answered the question a retry exists to ask, so the node fails instead of
  sleeping on a third party's number.

Lowering `KATRA_RETRY_ATTEMPTS` still works and is still the blunt instrument.
The budget is what makes reaching for it rare.

`max_source_bytes` is the **total across all of a job's sources**, not a bound
on any one of them: there is deliberately no per-source cap, since it would
forbid only shapes the total already permits. Both bounds are in UTF-8 bytes
rather than tokens, so the public contract does not change when a deployment
changes vendor.

A file on any version other than the one the loader supports fails to load, so
every deployment edits its file rather than inheriting a default for a contract
its callers can see. There are no backoff knobs: `katra.retry` pins
the curve, because it does not vary by deployment.

## Environment variables

Each variable that the service reads has the prefix `KATRA_`. The service
reads no variable with the prefix `ANALYSIS_`, and it stops when one is set:
the startup fails with a message that names each one, and each provider call
is refused. So a switch such as `ANALYSIS_OFFLINE` cannot look as if it is on
while the service ignores it. Give each such variable the prefix `KATRA_`.

### The Deployment Settings in the job store

The Settings, Frameworks and Sign-in pages of the first-run app save each
setting that they change as a row in the job store (ADR 0153). So each start
and each new container read the same values. Katra reads no settings file.
The process environment gives each setting that cannot be a row:

- the job store settings, which the store needs before it can read a row;
- the [network settings](#network-settings);
- `KATRA_SECRET_KEY_FILE` and `KATRA_SECRET_OLD_KEY_FILE`;
- `KATRA_SETUP_CODE` and `KATRA_RECOVERY`;
- `KATRA_SETTINGS_DIR`.

A variable of the process environment overrides the row of its setting. The
Settings, Frameworks and Sign-in pages show that setting in a disabled field,
with the tag "Set by the environment" and the variable, and a save refuses it.
Use the process environment to repair a value that stops the engine. The
launcher loads the file of the operator, for example `docker run --env-file`
or systemd `EnvironmentFile=`. An operator who starts Katra from a shell
exports each variable.

Each value from the process environment and from a row passes one rule. A
value is printable, has 4,096 characters or fewer, has no whitespace at either
end, has no `\` and no `$`, and does not start with `'` or `"`. The engine does
not start when a value breaks the rule, and the diagnostic page names the
variable and never the value.

The rows have one revision number. A save sends the revision that the page
loaded. It writes the changed rows, the next revision and its Audit Record in
one transaction. A save from a page that loaded an older
revision gets a 409. Each request reads the revision with its session row.
When the revision is newer than the Deployment that the app holds, the request
builds the new Deployment, once for each revision. A revision that does not
build empties the cell of the app, and the error line names the host name and
the setting.

### The session timeouts

The Sign-in page sets the two timeouts of a web Session in its "Sessions"
section (ADR 0139). A save refuses a value outside its range.

| Variable | Range | Default |
| --- | --- | --- |
| `KATRA_SESSION_IDLE_MINUTES` | 5 to 60 minutes with no request | 60 |
| `KATRA_SESSION_LIFETIME_HOURS` | 1 to 24 hours in all | 8 |

A request writes the last use of its Session only where the stored one is a
minute old or older. So a Session can end up to a minute before its idle
timeout.

A value outside its range, for example from the process environment, takes
the strictest value of the range: 5 minutes idle and 1 hour in all
(ADR 0152). Katra then writes an error line, and each administration page
shows a banner until an administrator corrects the value. A change applies at
the next request of each Session.

### The secret key

The job store holds each vendor key as a ciphertext under the secret key. The
database does not hold the secret key, so a copy of the database alone does
not show a key (ADR 0150). Each ciphertext is AES-256-GCM with a new random
96-bit nonce. It starts with the key ID, the first 8 bytes of the SHA-256 of
the key. The associated data is the row and the field, so a ciphertext that
somebody copies to another row does not decrypt.

- `KATRA_SECRET_KEY_FILE` names a file of 32 random bytes. It is a secret
  file, so the rules of the next section apply. A missing file, a file of
  another length or a file with a bad mode stops the start.
- With no `KATRA_SECRET_KEY_FILE`, the first saved key makes `secret.key` in
  the settings directory, with mode `0600`, and the log names its path. Back
  the file up. The app makes the key only when the job store holds no key ID.

The settings directory is `$XDG_CONFIG_HOME/katra/`. When `XDG_CONFIG_HOME`
is unset or is not an absolute path, it is `~/.config/katra/`. Set
`KATRA_SETTINGS_DIR` to use another directory. Put the directory on a volume,
or set `KATRA_SECRET_KEY_FILE`: a container that loses the key loses each
stored key. In the image of the [`Dockerfile`](../Dockerfile), the settings
directory is `/home/katra/.config/katra` and the job store is in
`/home/katra/.local/share/katra`. Put both on a volume
([Run the app in a container](First-Run.md#run-the-app-in-a-container)).

The job store records the ID of the key that encrypted its keys. A save of a
key refuses when the loaded key is not the key of that ID. When no loaded key
matches the stored key ID, the engine does not start. The Settings page then
offers a reset to an administrator who logged in during the last 15 minutes.
After the administrator types `reset the secrets`, the reset clears each
vendor key and each client secret of an identity source. It writes an Audit
Record. After the reset, the next saved key uses the loaded key. With no loaded
key, it makes a new `secret.key`.

The `/v1` service reads the key and never makes one. Set
`KATRA_SECRET_KEY_FILE` for it, unless it shares the settings directory of the
first-run app. When the job store names a key that `/v1` did not load, `/v1`
reads the key files again.

To change the key, set `KATRA_SECRET_KEY_FILE` to the new key and
`KATRA_SECRET_OLD_KEY_FILE` to the key in use, and restart the first-run app.
Its start re-encrypts each stored key and each client secret in one
transaction and writes one Audit Record. Then remove
`KATRA_SECRET_OLD_KEY_FILE`. To replace a generated key, name `secret.key` in
`KATRA_SECRET_OLD_KEY_FILE`. Only a start of the first-run app changes the key.

### One instance on Cloud Run

Katra runs as one **Instance** on one job store (ADR 0154). Each start fails
each `running` job with a message. The first-run app and the `/v1` service
each keep each `queued` job and start it on their own Deployment when a
place is free and no older job waits, or when an older job of the other app
waited 15 seconds ([The install limit](#the-install-limit)). A job that
ends after a later start failed it stays failed, and nothing settles it two
times.

The steps below deploy the first-run app as one Cloud Run service. Where
Google's documentation does not settle a point, a step tells you what to
check.

#### What Cloud Run changes

Cloud Run changes three things that Katra needs:

- **The network.** The front end of Cloud Run terminates TLS and sends plain
  HTTP to one container, the ingress container, which listens on `0.0.0.0`.
  A passkey needs an `https` Public Origin. The start refuses an `https`
  origin on a bind that is not loopback, unless the app serves TLS itself or
  `KATRA_TLS_TERMINATION` is `platform` (ADRs 0141, 0177). So use one of two
  setups:
  - **Two containers.** A second container in the same service, a proxy,
    takes the requests and forwards them to Katra on `127.0.0.1`. The
    containers of one instance share `localhost`. The steps below give this
    setup.
  - **One container.** Katra is the ingress container, on `0.0.0.0` with
    `KATRA_TLS_TERMINATION=platform`.
    [The one-container setup](#the-one-container-setup) gives the changes to
    the steps.
- **The files.** Cloud Run keeps each file that a container writes in the
  memory of the instance, and the file is gone when the instance stops. So a
  SQLite job store, a `filesystem` object root and a generated `secret.key`
  are gone at each new instance. Keep the jobs in PostgreSQL on Cloud SQL and
  the objects in a Cloud Storage bucket, and give the secret key from Secret
  Manager.
- **The secret files.** Cloud Run mounts a Secret Manager secret as a file.
  In the second-generation environment and in a service with two containers,
  root owns the file, and its default mode is `0444`. The app refuses a secret
  file that other users can read ([File permissions](#file-permissions)). The
  app runs as the user `katra`. A mode of `0400` lets only root read the file,
  and a mode of `0440` works only where the group of the file is `katra`,
  which Google does not document. So a start script copies each secret to a
  file that only `katra` can read.

#### The settings of the service

Set the service so that one instance runs at all times:

- Use instance-based billing (`--no-cpu-throttling`). With request-based
  billing, Cloud Run gives CPU only while a request runs, so a job stops after
  each response.
- Set the minimum number of instances and the maximum number of instances to
  1. Cloud Run can remove an instance whose CPU use stays low, and a job mostly
  waits for a model.
- Use the second-generation execution environment. The diagram reader and the
  image decoder run under a seccomp filter that the app puts on itself
  (ADR 0165, `katra.sandbox`). Where the kernel refuses the filter, the
  launcher exits with `FAULT_EXIT`, the service refuses each job with a
  diagram Source, and each image read fails. The rule engine then runs with no
  sandbox, and the service logs one warning at its start (ADR 0187). The first
  generation runs on gVisor, which emulates most but not all system calls. No
  test shows that gVisor applies a filter that the app puts on itself. The
  second generation is a microVM with full Linux.
- Give the Katra container at least 2 GiB of memory, the memory limit of the
  container in
  [Run the app in a container](First-Run.md#run-the-app-in-a-container). The
  second generation needs at least 512 MiB. The files that the app writes
  outside a volume mount use that memory too.

Cloud Run can still stop the instance. The next start fails the job that ran
on it. A deploy starts a new instance, which fails each job that runs, so
deploy when no job runs.

#### 1. Build the two images

Build the image of Katra with the `gcs` extra, and add each extra that your
vendors need
([Run the app in a container](First-Run.md#run-the-app-in-a-container)):

```sh
docker build --build-arg KATRA_EXTRAS="gcs" -t katra-web .
```

In a new directory `cloud-run`, write the start script `start.sh`. It copies
each mounted secret under `/secrets` to `/home/katra/secrets` with mode `0400`
and the owner `katra`, and then runs the command. The script uses `exec`, so
Python gets `SIGTERM`:

```sh
#!/bin/sh
set -eu
install -d -m 0700 /home/katra/secrets
for file in /secrets/*/*; do
  install -m 0400 "$file" "/home/katra/secrets/$(basename "$file")"
done
exec "$@"
```

Write `cloud-run/Dockerfile`:

```dockerfile
FROM katra-web
COPY --chmod=0755 start.sh /app/start.sh
ENTRYPOINT ["/app/start.sh"]
CMD ["python", "-m", "webapp.main"]
```

In a new directory `cloud-run-proxy`, write the nginx configuration
`default.conf`. The proxy listens on port 8080 and forwards to Katra on
`127.0.0.1:8000`, the default of `KATRA_PORT`. It keeps the `Host` header,
because the app refuses a request whose `Host` header does not name the host
of the Public Origin. It appends its peer to `X-Forwarded-For`
([A proxy in front of the app](#network-settings)). The body limit is 21 MiB.
A job body has up to two times `max_source_bytes`, which is 20 MiB at most. An
image upload has a body of up to about 13 MB. The progress stream of a job
sends nothing while the job waits for a model, so the read timeout is one hour,
not the default of 60 seconds:

```nginx
server {
    listen 8080;
    client_max_body_size 21m;
    location / {
        proxy_read_timeout 1h;
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

Write `cloud-run-proxy/Dockerfile`, with a pinned version of the nginx image:

```dockerfile
FROM nginx:<version>
COPY default.conf /etc/nginx/conf.d/default.conf
```

Build both images and push them to Artifact Registry:

```sh
docker build -t <region>-docker.pkg.dev/<project>/<repository>/katra:<tag> cloud-run
docker build -t <region>-docker.pkg.dev/<project>/<repository>/katra-proxy:<tag> cloud-run-proxy
docker push <region>-docker.pkg.dev/<project>/<repository>/katra:<tag>
docker push <region>-docker.pkg.dev/<project>/<repository>/katra-proxy:<tag>
```

#### 2. Make the database and the bucket

The job store refuses a Unix socket, so do not use the `/cloudsql` socket.
The app connects to a private IP address of Cloud SQL with TLS and
`verify-full` ([PostgreSQL](HTTP-API.md#postgresql)). CI tests PostgreSQL 17.

1. Set up private services access in the VPC network. Cloud SQL needs it for
   a private IP address.
2. Make the Cloud SQL instance with a private IP address only and the shared
   CA mode.
   `verify-full` checks that the server certificate names the host of the URL.
   In the shared CA mode and in the customer-managed CA mode, the certificate
   names the DNS name of the Cloud SQL instance. In the default per-instance
   CA mode, it names that DNS name only with Private Service Connect:

   ```sh
   gcloud sql instances create katra-db --database-version=POSTGRES_17 \
     --region=<region> --network=<network> --no-assign-ip \
     --server-ca-mode=GOOGLE_MANAGED_CAS_CA --ssl-mode=ENCRYPTED_ONLY
   ```

3. Read the DNS name of the Cloud SQL instance and its private IP address:

   ```sh
   gcloud sql instances describe katra-db --format="value(dnsName)"
   gcloud sql instances describe katra-db --format="value(ipAddresses)"
   ```

4. Make the DNS name resolve in the VPC network: in a Cloud DNS private zone
   of the network, make an `A` record of the DNS name to the private IP
   address.
5. Write the CA certificates of the server to a file:

   ```sh
   gcloud sql ssl server-certs list --instance=katra-db \
     --format="value(ca_cert.cert)" > server-ca.pem
   ```

6. Make the database `katra`, the migration user `katra_migrate` and the
   service user `katra`, each user with its own password. To use no database
   password, read
   [Cloud Run with no database password](#cloud-run-with-no-database-password)
   first. Give the grants of
   [The migration step](HTTP-API.md#the-migration-step) with a client that
   reaches the private IP address.
7. Make the bucket, with the settings and the two roles of
   [The `gcs` object store](HTTP-API.md#the-gcs-object-store).

#### 3. Put the secrets in Secret Manager

Make the secret key, a file of 32 random bytes, and store it. Without
`KATRA_SECRET_KEY_FILE`, the first stored secret makes `secret.key` in the
memory of the Cloud Run instance. The next instance does not have the file,
so no loaded key matches the stored key ID, and the engine does not start
until an administrator resets the stored secrets
([The secret key](#the-secret-key)). Secret Manager keeps the key, so delete
the local file:

```sh
head -c 32 /dev/urandom > secret.key
gcloud secrets create katra-secret-key --data-file=secret.key
rm secret.key
```

Store the two database passwords and the CA file of step 2. Each of the
first two commands reads the password from standard input, so the password
stays out of the shell history. Type the password, then Enter and Ctrl-D. The
app removes one final newline from a secret:

```sh
gcloud secrets create katra-db-password --data-file=-
gcloud secrets create katra-migrate-password --data-file=-
gcloud secrets create katra-db-ca --data-file=server-ca.pem
```

#### 4. Make the service account

Make a service account for the service alone, for example `katra-run`. Give
it these roles:

- `roles/secretmanager.secretAccessor` on each of the four secrets;
- the two roles on the bucket of
  [The `gcs` object store](HTTP-API.md#the-gcs-object-store). With
  `KATRA_OBJECT_CREDENTIALS=iam`, the store uses the identity of the metadata
  server, which is the service account of the service;
- for a `vertex` vendor row, the role of
  [Vertex AI with a service account](#vertex-ai-with-a-service-account).

#### 5. Run the migration as a Cloud Run job

The first-run app migrates only a SQLite database. Run the migration step
before the first start. The job reaches the private IP address through Direct
VPC egress, as the service does. Each secret mounts in a directory of its own
under `/secrets`:

```sh
gcloud run jobs create katra-migrate --region=<region> \
  --image=<region>-docker.pkg.dev/<project>/<repository>/katra:<tag> \
  --network=<network> --subnet=<subnet> --vpc-egress=private-ranges-only \
  --service-account=katra-run@<project>.iam.gserviceaccount.com \
  --set-secrets=/secrets/migrate/katra-migrate-password=katra-migrate-password:latest,/secrets/ca/server-ca.pem=katra-db-ca:latest \
  --set-env-vars=KATRA_DATABASE_URL=postgresql+asyncpg://katra_migrate@<dns-name>:5432/katra,KATRA_DATABASE_CREDENTIALS=password,KATRA_DATABASE_PASSWORD_FILE=/home/katra/secrets/katra-migrate-password,KATRA_DATABASE_CA_FILE=/home/katra/secrets/server-ca.pem \
  --args=python,-m,katra.migrations
gcloud run jobs execute katra-migrate --region=<region> --wait
```

The job is the first connection to the database, so it checks the network,
the DNS record and the certificate. When it fails with a certificate error,
make sure that the URL names the DNS name of step 2, not the IP address.

The job keeps its image. For each new build, give the job the new image and
run it before the deploy of step 6:

```sh
gcloud run jobs update katra-migrate --region=<region> \
  --image=<region>-docker.pkg.dev/<project>/<repository>/katra:<new tag>
gcloud run jobs execute katra-migrate --region=<region> --wait
```

#### 6. Deploy the service

Write the environment of the Katra container to `katra-env.yaml`. This file
holds no secret. Set `KATRA_PUBLIC_ORIGIN` after step 7:

```yaml
KATRA_BIND: 127.0.0.1
KATRA_PORT: "8000"
KATRA_TRUSTED_PROXIES: 127.0.0.1
KATRA_JOB_STORE: sql
KATRA_DATABASE_URL: postgresql+asyncpg://katra@<dns-name>:5432/katra
KATRA_DATABASE_CREDENTIALS: password
KATRA_DATABASE_PASSWORD_FILE: /home/katra/secrets/katra-db-password
KATRA_DATABASE_CA_FILE: /home/katra/secrets/server-ca.pem
KATRA_OBJECT_STORE: gcs
KATRA_OBJECT_BUCKET: <bucket>
KATRA_OBJECT_CREDENTIALS: iam
KATRA_SECRET_KEY_FILE: /home/katra/secrets/secret.key
```

Cloud Run closes a request at its timeout, 5 minutes by default. So
`--timeout=3600`, the maximum, keeps the progress stream of a job open.

Deploy the two containers. The flags of the service come before the first
`--container`. The proxy is the ingress container, because it is the one
container with `--port`. Cloud Run gives no port to the Katra container, which
listens on `127.0.0.1` only:

```sh
gcloud run deploy katra --region=<region> \
  --execution-environment=gen2 --no-cpu-throttling \
  --min-instances=1 --max-instances=1 \
  --network=<network> --subnet=<subnet> --vpc-egress=private-ranges-only \
  --service-account=katra-run@<project>.iam.gserviceaccount.com \
  --allow-unauthenticated --timeout=3600 \
  --container=proxy \
  --image=<region>-docker.pkg.dev/<project>/<repository>/katra-proxy:<tag> \
  --port=8080 \
  --container=katra \
  --image=<region>-docker.pkg.dev/<project>/<repository>/katra:<tag> \
  --memory=2Gi --env-vars-file=katra-env.yaml \
  --set-secrets=/secrets/key/secret.key=katra-secret-key:latest,/secrets/db/katra-db-password=katra-db-password:latest,/secrets/ca/server-ca.pem=katra-db-ca:latest
```

#### 7. Set the final origin, then open the setup

A passkey belongs to the host of the Public Origin, so set the final origin
before the setup ([Network settings](#network-settings)). Read the URL of the
service, or use the host of your own domain:

```sh
gcloud run services describe katra --region=<region> --format="value(status.url)"
```

Add the origin, for example `KATRA_PUBLIC_ORIGIN: https://<host>`, to
`katra-env.yaml`, and run the deploy of step 6 again. Then do these checks:

1. Open `https://<host>/healthz`. An answer shows that the proxy reaches
   Katra. This route accepts each `Host` header.
2. Open `https://<host>/`. A `400` with "Invalid host header" shows that the
   `Host` header did not reach Katra unchanged. Google does not document that
   its front end keeps the `Host` header.
3. Find the Setup Code link in the log of the Katra container, in Cloud
   Logging. Use the link that the start with the final origin wrote. Open it
   and make the administrator account.
4. Read the address of each request in the access log of the proxy. The
   rate limit counts each client by that address, the peer of the proxy.
   Google does not document that address or the `X-Forwarded-For` header of
   its front end. When each request shows the same address, the rate limit
   counts all clients as one client.

#### The one-container setup

In this setup, Katra is the one container of the service, so it is the
ingress container. Cloud Run sends plain HTTP to it on `0.0.0.0`, and
`KATRA_TLS_TERMINATION=platform` lets the app start with the `https` origin
([Network settings](#network-settings), ADR 0177). Do the steps above with
these changes:

- In step 1, build only the image of Katra. Do not build the proxy image.
- In step 6, put these lines in `katra-env.yaml` in place of the lines
  `KATRA_BIND`, `KATRA_PORT` and `KATRA_TRUSTED_PROXIES`:

  ```yaml
  KATRA_BIND: 0.0.0.0
  KATRA_PORT: "8080"
  ```

  Do not set `KATRA_TLS_TERMINATION` yet. It needs an `https` origin, and the
  origin comes in step 7, so the first deploy would not start. The first
  deploy runs the default `http` `localhost` origin. The `Host` check then
  refuses each request through Cloud Run except `GET /healthz`. The first
  start logs the warning for an `http` origin on a bind that is not loopback,
  and step 7 replaces it.

- In step 6, deploy one container. Cloud Run sends each request to the port
  of `--port`, and `KATRA_PORT` must have the same value. Katra does not read
  the `PORT` variable that Cloud Run sets:

  ```sh
  gcloud run deploy katra --region=<region> \
    --execution-environment=gen2 --no-cpu-throttling \
    --min-instances=1 --max-instances=1 \
    --network=<network> --subnet=<subnet> --vpc-egress=private-ranges-only \
    --service-account=katra-run@<project>.iam.gserviceaccount.com \
    --allow-unauthenticated --timeout=3600 \
    --image=<region>-docker.pkg.dev/<project>/<repository>/katra:<tag> \
    --port=8080 --memory=2Gi --env-vars-file=katra-env.yaml \
    --set-secrets=/secrets/key/secret.key=katra-secret-key:latest,/secrets/db/katra-db-password=katra-db-password:latest,/secrets/ca/server-ca.pem=katra-db-ca:latest
  ```

- In step 7, add these two lines to `katra-env.yaml` together, and run the
  deploy again:

  ```yaml
  KATRA_PUBLIC_ORIGIN: https://<host>
  KATRA_TLS_TERMINATION: platform
  ```

  An answer at check 1 shows that Cloud Run reaches Katra. Do not do check 4,
  because there is no proxy and no access log of a proxy.

The start logs a warning that names `KATRA_TLS_TERMINATION`, the bind and the
port. On Cloud Run, the platform is the only path to the port. On any other
host, this setting exposes plain HTTP on the network.

Nobody has run Katra on Cloud Run, so two points are not measured. Check each
one before wider use:

- **The hop into the container.** Google documents that its front end sends
  the request to Cloud Run on an encrypted channel. It does not document how
  the last hop into the instance is protected. ADR 0177 records that hop as
  an exception to ASVS 12.3.3.
- **The client address of the rate limit.** Without `KATRA_TRUSTED_PROXIES`,
  the app counts each TCP peer as one client. Google does not document the
  peer address or the `X-Forwarded-For` header that the container receives.
  Katra writes no access log. Each audit record holds the client address,
  which is the TCP peer while `KATRA_TRUSTED_PROXIES` is unset, and
  [the Audit page](Web-App.md#the-audit-page) shows it. After the setup, log
  in from two networks and read the two addresses there. When the requests
  come through a few addresses of Cloud Run, the rate limit counts all
  clients as one client, so a login limit of one person can stop the others.
  Keep `KATRA_TRUSTED_PROXIES` unset until you know those addresses.

#### Cloud Run with no database password

With `KATRA_DATABASE_IAM=cloudsql`, the service and the migration job log in to
Cloud SQL as their service accounts ([PostgreSQL](HTTP-API.md#postgresql)). The
connection keeps the private IP address, the DNS name and `verify-full`. The
`gcs` extra of step 1 includes the `gcp` extra of this login. Nobody has run
this setup on Cloud Run. Do the steps above with these changes:

- In step 2, add the flag of the IAM login to the command that makes the Cloud
  SQL instance: `--database-flags=cloudsql.iam_authentication=on`.
- In step 2, make a service account for the migration and one for the service,
  and do not make the users `katra_migrate` and `katra`. The name of the
  database user is the email address without `.gserviceaccount.com`:

  ```sh
  for account in katra-migrate katra-run; do
    gcloud iam service-accounts create "$account"
    gcloud projects add-iam-policy-binding <project> \
      --member="serviceAccount:$account@<project>.iam.gserviceaccount.com" \
      --role=roles/cloudsql.instanceUser
    gcloud sql users create "$account@<project>.iam" --instance=katra-db \
      --type=cloud_iam_service_account
  done
  ```

- In step 2, give the grants with a client that reaches the private IP address.
  Run these statements in the database `katra` as a user with the
  `cloudsqlsuperuser` role. An administrator can be an IAM user too, from
  `gcloud sql users create` with `--type=cloud_iam_user` and
  `--database-roles=cloudsqlsuperuser`. That user needs
  `roles/cloudsql.instanceUser` too:

  ```sql
  GRANT USAGE, CREATE ON SCHEMA public TO "katra-migrate@<project>.iam";
  GRANT USAGE ON SCHEMA public TO "katra-run@<project>.iam";
  ```

  Then run this statement as `katra-migrate@<project>.iam`, because it sets the
  grants on the tables that this user makes:

  ```sql
  ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "katra-run@<project>.iam";
  ```

  The password of that login is the output of this command. Give it to `psql` in
  the `PGPASSWORD` variable, because it is too long for a password prompt. Your
  account needs `roles/iam.serviceAccountTokenCreator` on `katra-migrate` for
  the command:

  ```sh
  gcloud sql generate-login-token \
    --impersonate-service-account=katra-migrate@<project>.iam.gserviceaccount.com
  ```

- In step 3, do not make the secrets `katra-db-password` and
  `katra-migrate-password`.
- In step 4, `katra-run` exists. Give it the other roles of the step, with
  `roles/secretmanager.secretAccessor` on `katra-secret-key` and `katra-db-ca`.
  Give `katra-migrate` that role on `katra-db-ca` only.
- In step 5, make the job with the service account `katra-migrate`:

  ```sh
  gcloud run jobs create katra-migrate --region=<region> \
    --image=<region>-docker.pkg.dev/<project>/<repository>/katra:<tag> \
    --network=<network> --subnet=<subnet> --vpc-egress=private-ranges-only \
    --service-account=katra-migrate@<project>.iam.gserviceaccount.com \
    --set-secrets=/secrets/ca/server-ca.pem=katra-db-ca:latest \
    --set-env-vars=KATRA_DATABASE_URL=postgresql+asyncpg://katra-migrate%40<project>.iam@<dns-name>:5432/katra,KATRA_DATABASE_CREDENTIALS=iam,KATRA_DATABASE_IAM=cloudsql,KATRA_DATABASE_CA_FILE=/home/katra/secrets/server-ca.pem \
    --args=python,-m,katra.migrations
  ```

- In step 6, put these lines in `katra-env.yaml` in place of the lines
  `KATRA_DATABASE_URL`, `KATRA_DATABASE_CREDENTIALS` and
  `KATRA_DATABASE_PASSWORD_FILE`:

  ```yaml
  KATRA_DATABASE_URL: postgresql+asyncpg://katra-run%40<project>.iam@<dns-name>:5432/katra
  KATRA_DATABASE_CREDENTIALS: iam
  KATRA_DATABASE_IAM: cloudsql
  ```

- In step 6, remove `/secrets/db/katra-db-password=katra-db-password:latest`
  from `--set-secrets`.

These changes also apply to [the one-container setup](#the-one-container-setup).

### File permissions

The first-run app and the `/v1` service check the permissions of the settings
directory and of each secret file when they open it. The check reads the open
file, so a file that replaces the path after the open does not pass. The
service refuses:

- the settings directory that holds `secret.key`, when the group or other
  users can write it;
- a secret file when the group or other users can write it, or when other
  users can read it. Group read is allowed, so a Kubernetes `fsGroup` mount
  works;
- a file whose owner is not the process user or root.

A refusal names the file and its mode. A Kubernetes secret volume has mode
`0644` by default, and a Docker secret has mode `0444`. Set the mode of each to
`0440` or `0400`. On Cloud Run, in the second-generation environment and in
a service with two containers, root owns each secret file; see
[One instance on Cloud Run](#one-instance-on-cloud-run).

A secret file is a file that one of these variables names: the `_FILE`
variable of each vendor key, `KATRA_OBJECT_ACCESS_KEY_ID_FILE`,
`KATRA_OBJECT_SECRET_ACCESS_KEY_FILE`,
`KATRA_OBJECT_SERVICE_ACCOUNT_KEY_FILE`, `KATRA_DATABASE_PASSWORD_FILE`,
`KATRA_SECRET_KEY_FILE`, `KATRA_SECRET_OLD_KEY_FILE`, `KATRA_TLS_KEY_FILE`
and the generated `secret.key`. `KATRA_TIERS_FILE`, `KATRA_DATABASE_CA_FILE`
and `KATRA_TLS_CERT_FILE` do not name a secret.

The secret is the content of the file without one final newline, because an
editor ends a file with a newline. The secret must not be empty, must be printable, must have no whitespace at either end,
and must have 4,096 characters or fewer. A space, a `\` or a `$` inside a
secret is allowed. A refusal names the variable and the rule, and never the
secret. The service account key of `KATRA_OBJECT_SERVICE_ACCOUNT_KEY_FILE`
is one exception: it is the JSON file as Google downloads it, with its line
breaks, and at most 16 KiB. Its `token_uri` must be
`https://oauth2.googleapis.com/token`, and its `universe_domain` must be absent
or `googleapis.com`. The Settings page takes the key as one
line of 4,096 characters or fewer, under the rule of each other secret.
The key of `KATRA_TLS_KEY_FILE` is the other exception: it is a PEM file with
its line breaks, and only the permission rule above applies to it.

### Config paths (override where files are read from)

| Variable | Overrides |
| --- | --- |
| `KATRA_DOMAINS_DIR` | `domains/` |
| `KATRA_PROMPTS_DIR` | `prompts/` |
| `KATRA_FRAMEWORKS_DIR` | `frameworks/` |
| `KATRA_TIERS_FILE` | `config/model_tiers.toml` |
| `KATRA_SAMPLING` | `config/sampling.toml` |
| `KATRA_RESILIENCE` | `config/resilience.toml` |
| `KATRA_BLESSED_FINGERPRINTS` | `config/blessed-fingerprints.toml` |
| `KATRA_FRAMEWORKS_FILE` | `config/frameworks.toml` |

**Three text roots, not four.** `frameworks/<name>/` holds one framework
package's text — its lanes' skills and exemplars, its critic, its disclaimer, its
output contract, its severity rubric where its record grades harm, and the
reference notes and worked cases its own rules retrieve. The output contract says
what one claim is and which fields carry it, which is why it is the package's and
not the shared `analyze.md`'s: a record that grades nothing cannot read a field
list naming `severity`. `domains/` holds the shared domain packs,
which stay the service's because their retrieval key reads the neutral system
model rather than any package's rules. No variable relocates the knowledge
corpus: it lives in the package whose rules select it. See
[ADR 0011](adr/0011-package-text-follows-its-retrieval-key.md).

**The service refuses a framework text that breaks one of these rules.** It checks
each Markdown file of `frameworks/<name>/` at its start, before any model call:

- A file has at most 65,536 bytes, and the files of one package have at most
  524,288 bytes.
- A line holds letters, digits, punctuation, symbols and spaces. It holds no tab,
  no control or format character, and no emoji.
- A `{` opens a JSON object with a key, so the next character after any spaces and
  line ends is a `"`. Thus no text can name the stored data of a job.
- `disclaimer.md` has 1 to 2,000 characters.

The refusal names the file, and the line for a character or a `{`. It does not
repeat the text. The service applies the rules again each time it reads the folder.
So a file that changes after the start and breaks a rule can stop a job, and no
model reads it.

**`KATRA_FRAMEWORKS_DIR` moves only the Markdown texts.** The service reads
`framework.toml`, the rules and the catalog of a framework from the folder of the
install. The other folder can leave these files out. If it holds one, the file must be
equal to the file of the install, and no link. The service does not start where one
differs, or where a folder holds a file that no part of the service reads. See
[ADR 0188](adr/0188-a-folder-of-data-describes-a-framework.md).

A variable **picks which file is read**; it never layers a second file over the
first. A set-but-empty value is a deploy mistake and raises rather than
falling back to a default. Unset, the default is this checkout's top-level
copy when running from a clone, or the copy bundled into the wheel
(`katra/_bundled/`) when installed via `pip` — whichever the
installation has. Either way exactly one file exists at a resolved default
path; nothing merges the two.

These apply to the **whole deployment**, not only the service: an eval sweep
reads the same files, and promoting a sweep winner re-pins the same
`sampling.toml` and blesses into the same manifest. Redirect a path and
everything follows it — which is what makes grading a configuration you do not
run impossible rather than merely discouraged.

**Keep a local edit outside the repository.** Every file in the table is
tracked, so an edit to `config/model_tiers.toml` in a clone blocks the next
`git pull` until it is stashed or reverted. Copy the file to a path outside
the checkout, point the variable at that path, and restore the tracked file:

```bash
cp config/model_tiers.toml ~/.config/katra/model_tiers.toml
git checkout -- config/model_tiers.toml
export KATRA_TIERS_FILE=~/.config/katra/model_tiers.toml
```

Set the variable in whatever starts the process: the shell profile, the
service unit, the container environment. Outside the checkout rather than an
ignored file inside it, because a `git clean` deletes an ignored file and a
`.gitignore` line for one machine does not belong in a shared file. The cost
is that an upstream change to the tracked file does not reach the copy:
after a pull, diff the tracked file against the copy and carry over what you
want. The same pattern covers `sampling.toml` and `resilience.toml`.

### Model overrides (deploy-time, no image rebuild)

| Variable | Effect |
| --- | --- |
| `KATRA_MODEL_BASE_VENDOR` / `KATRA_MODEL_BASE_MODEL` | Overrides the `base` tier's pair. |
| `KATRA_MODEL_STRONG_VENDOR` / `KATRA_MODEL_STRONG_MODEL` | Overrides the `strong` tier's pair. |
| `KATRA_MODEL_NODE_<NODE>_VENDOR` / `KATRA_MODEL_NODE_<NODE>_MODEL` | Gives one node an override. See [Node overrides](#node-overrides). |
| `KATRA_MODEL_REVIEW_INDEPENDENCE` | Sets `review_independence`: `shared`, `distinct_model` or `distinct_source_vendor`. |

`_MODEL` **alone** is the ordinary case — retune a tier's model on a deployed
revision. `_VENDOR` alone is a **startup error**: a mismatched pair such as
`anthropic` + `gemini-3.8-flash` passes every downstream check and would only die
on the first node of a paid-for job.

Any unrecognised `KATRA_MODEL_*` variable also raises. That is deliberate: a
deployment that sets `KATRA_MODEL_FLASH` must fail loudly rather than have it
silently ignored while the tier quietly runs the file's model. A
`KATRA_MODEL_REVIEW_VENDOR` or `KATRA_MODEL_REVIEW_MODEL` variable gets a
message that names the critic override. A lane override has no variable: set
it in the file.

### Sampling overrides

`KATRA_SAMPLING_{TIER}_{PARAM}` retunes one tier's decoding at deploy time,
validated **identically** to a file value. `{TIER}` is `BASE` or `STRONG`. An
override's own sampling block has no variable.

| Variable | Effect |
| --- | --- |
| `KATRA_SAMPLING_{TIER}_TEMPERATURE` | Overrides the tier's `temperature`. |
| `KATRA_SAMPLING_{TIER}_TOP_P` | Overrides the tier's `top_p`. |
| `KATRA_SAMPLING_{TIER}_SEED` | Overrides the tier's `seed`. |
| `KATRA_SAMPLING_{TIER}_THINKING` | Overrides the tier's `thinking` (`low`/`medium`/`high`). |
| `KATRA_SAMPLING_{TIER}_MAX_OUTPUT_TOKENS` | Sets the tier's `max_output_tokens`, in place of the cap that the service chooses. |
| `KATRA_SAMPLING_{TIER}_CONSTRAIN_OUTPUT` | Overrides the tier's `constrain_output`. Only the literals `true` and `false` are accepted — anything else raises. |
| `KATRA_SAMPLING_{TIER}_STRUCTURED_OUTPUT` | Overrides the tier's `structured_output` (`auto`/`native`/`tool`). |

Only these are overridable. A variable naming a reserved (`candidate_count`),
unsupported (`top_k`) or forbidden param raises `not overridable`. Treat this as a
temporary escape hatch: an override changes the run's fingerprint, so a run using
one reads as **uncertified**. To change sampling for real, edit the file and back
it with a measurement — see [Tuning the models](../evals/TUNING.md).

### Resilience overrides

| Variable | Effect | Range |
| --- | --- | --- |
| `KATRA_RETRY_ATTEMPTS` | Total attempts per LLM call. | 1 to 10 |
| `KATRA_TIMEOUT_MS` | Per-request timeout, milliseconds, for a request pinned to no upstream with a row in `[bounds_by_upstream]`. | 1 to 3,600,000 |
| `KATRA_MAX_SOURCE_BYTES` | Total UTF-8 bytes across all of a job's sources. | 1 to 10,485,760 |
| `KATRA_MAX_SOURCES` | How many sources one job may carry. | 1 to 100 |
| `KATRA_MAX_OWNER_FILES` | How many Owner Files one owner keeps in the web app's Files section. | 1 to 10,000 |
| `KATRA_MAX_CONTROLS` | How many Controls one owner keeps in the web app's Controls section. | 1 to 1,000 |
| `KATRA_JOB_DEADLINE_MS` | Wall-clock budget for one whole job, milliseconds, where no pinned upstream has a row in `[bounds_by_upstream]`. Turn it down to shed load. | 1 to 86,400,000 |
| `KATRA_WAVE_ALLOWANCE_MS` | What the deadline of a job adds for each wave of calls beyond the one-call path, milliseconds (ADR 0174). Not measured. | 0 to 3,600,000 |
| `KATRA_RETRY_BUDGET_RATIO` | Retries as a share of successful requests. Turn it down to give up sooner under sustained failure. | over 0, to 1 |
| `KATRA_BUDGET_WINDOW_SECONDS` | Width of the rolling budget window. | 1 to 2,592,000 |
| `KATRA_MAX_JOBS_PER_WINDOW` | Jobs one owner may start per window. Turn it down to shed load. | 1 to 100,000 |
| `KATRA_MAX_TOKENS_PER_WINDOW` | Tokens one owner may commit per window. | 1 to 10<sup>12</sup> |
| `KATRA_GLOBAL_MAX_TOKENS_PER_WINDOW` | Tokens every owner may commit per window, together. Turn it down to protect a provider quota mid-incident. | 1 to 10<sup>12</sup> |
| `KATRA_MAX_ACTIVE_JOBS` | Jobs one owner may have in flight. Turn it down to shed load; raising it multiplies by the lane count of the frameworks a job names. | 1 to 100 |
| `KATRA_INSTALL_RUNNING_JOBS` | Jobs of every account that run at one time. A job over it waits in the queue. | 1 to 1000 |

The loader refuses a value outside its range, and so does a save on the
Settings page. The page shows each range and checks it before it saves.

### How strictly each override family is checked

The three families do **not** treat an unrecognised variable the same way, and
the difference is worth knowing before you debug a setting that appears to have
no effect.

| You set | Result |
| --- | --- |
| `KATRA_MODEL_BASE_MODLE` (typo) | **Startup fails**: `unrecognised model override(s)` |
| `KATRA_MODEL_FLASH` (stale v2 name) | **Startup fails**: same check |
| `KATRA_SAMPLING_BSAE_SEED` (typo'd tier) | **Startup fails**: `unknown tier 'BSAE'` |
| `KATRA_SAMPLING_BASE_TOP_K` (unsupported param) | **Startup fails**: `TOP_K is not overridable` |
| `KATRA_RETRY_ATEMPTS` (typo) | **Silently ignored** — the file's value stands |
| `KATRA_TIMEOUT_MSEC` (typo) | **Silently ignored** — the file's value stands |

The reason is naming, not intent. `KATRA_MODEL_*` and `KATRA_SAMPLING_*` are
namespaces those two loaders own, so each can enumerate every variable it
accepts and reject anything else in its namespace. The resilience knobs are bare
`KATRA_`-prefixed names, and `KATRA_` belongs to the whole application — it
also holds the config paths, the provider credentials and the job-store
selector. No single loader can claim it, so the resilience loader reads the
names it knows and cannot see that you meant another.

What makes the weaker guarantee tolerable is the **consequence**, which is also
why the two families differ in the first place:

- Model and sampling change *what* the model produces. A silently missed
  override there means a run recorded as using one configuration actually used
  another, which invalidates every measurement taken against it — so those
  fail closed, hard.
- Retry and timeout change only *how hard we try*, never which answer comes
  back. A silently missed override costs you resilience, never correctness, and
  cannot move an eval score.

So: **when a retry or timeout change appears to do nothing, suspect the variable
name first.** Nothing echoes these values back, and a set-but-empty value *is*
caught (`KATRA_RETRY_ATTEMPTS=` raises `is set but empty`) — it is only a
misspelled *name* that passes unnoticed.

### Optional passes

Two variables each add a pass to the graph. Both passes are on by default, so
a deployment that sets neither runs the graph the table states. A variable is
on only when it is `1`, `true`, `yes` or `on`. Any other non-empty value is
off, and an unset or empty variable keeps the default. A change takes effect at
the next restart.

| Variable | Status | What it does |
| --- | --- | --- |
| `KATRA_ASSERTIONS` | supported | Runs the assertion pass on every job. On by default; `false` turns it off (see below). |
| `KATRA_CAPABILITY_READER` | supported | Runs the capability reader on every job whose selection reads capabilities. On by default; `false` turns it off (see below). |

A retired experiment flag is not in the table, and a value left set is ignored.
A stored row of one, such as `KATRA_COMPACT_EXTRACTION`, is ignored too, and
the Settings page lists it with a button that removes it. Another retired
variable is refused only when a value left set would leak a secret or would
silently change a deployment's result, as the bare `KATRA_<VENDOR>_API_KEY` is
(see [Provider environment](#provider-environment)).

**The assertion pass.** By default, an `assert` node runs after the model
passes its validity check and before the lanes start. Set
`KATRA_ASSERTIONS=false` to turn it off. It reads
the same sources as extraction and records what they state as **assertions**:
one row for each fact, with its subject, its value, and the quote that supports
it. Code checks each quote against the source text and drops a row whose quote
it cannot find. See [Concepts](Concepts.md#assertion) for what the rows do.

- **Cost and time.** The pass adds one call on the `base` tier to every job,
  and the lanes wait for it, so it adds to the job's wall-clock time as well as
  to its charge.
- **Model.** The node runs on the `base` tier, unless `model_tiers.toml` gives
  `assert` an override. See [Node overrides](#node-overrides).
- **Report.** A report from a job with the pass on carries an `assertions`
  block: the catalog of rows and the rows code refused. With the pass off, the
  block is `null`. See [Report Schema](Report-Schema.md).
- **Use figures.** Each completed job whose report has an assertion record writes
  one `INFO` log line, `job <id> assertion use: {...}`. The line holds counts
  only: the rows, the refused rows, the open link questions, the `assert` node's
  time and charge, and for each framework the claims that cite a row, the claims
  that rest only on rows, and `catalog_leads`. The job store keeps no history, so
  collect these lines from the log. `run.py assertion-use` reads the same
  figures from archived reports.
- **Turn it off.** Set `KATRA_ASSERTIONS=false` and restart. Nothing stored
  changes shape.

**The capability reader.** By default, a `capabilities` node runs after the
model passes its validity check, in a job whose selected framework applies its
units by a rule over capabilities. Set `KATRA_CAPABILITY_READER=false` to
turn it off. It
reads the same sources as extraction and lists each capability the text says
the application has, with the quote that says it. Code keeps a row only where
the quote is in the source it names, and writes it into the system model as
`present`. The early capability questions, and the units the framework
decides before its lanes run, then read it.

- **Cost and time.** The reader adds one call on the `base` tier to such a
  job, about 4,000 prompt and 3,000 completion tokens on the shipped
  descriptions, and the passes after it wait for it.
- **Model.** The node runs on the `base` tier, unless `model_tiers.toml` gives
  `capabilities` an override. See [Node overrides](#node-overrides).
- **What it states.** Only `present`. A capability that an answer or another
  statement names is left as it is, and a later answer replaces the reader's
  statement.
- **Turn it off.** Set `KATRA_CAPABILITY_READER=false` and restart.
  Nothing stored changes shape.

### Provider environment

Each tier's vendor determines what credentials it needs; see
[Models and vendors](#models-and-vendors) for the table. If a selected vendor's
credentials are missing, the service still starts. The first submission
that needs them returns `503`, and the log names the missing variable. Offline
tests and the in-memory [stub runner](Integration-Guide.md) need none of this.

**`KATRA_OFFLINE`** refuses every live provider call. With it on (`1`,
`true`, `yes` or `on`), a call that would reach a provider raises an error
that names the route, before any request leaves the process. This covers
every graph node, every retry and the single-node replays. A scripted or
recorded response is not affected. The test suite turns it on for every test.
It guards against an accidental paid call; it is not a spend control.

### Job storage

The [HTTP app](HTTP-API.md) reads these variables at startup. The in-process
engine keeps no jobs and does not read them. An unset or unknown backend value
stops the startup. A set `KATRA_DATABASE_*` or `KATRA_OBJECT_*` variable
that the selected backend does not read also stops the startup. [Job
storage](HTTP-API.md#job-storage) in the HTTP API guide tells how to set up each
backend. The first-run app reads the same variables, and gives a SQLite
default for each one that is unset; see
[Where the runs are kept](Web-App.md#where-the-runs-are-kept).

| Variable | Values | Rule |
| --- | --- | --- |
| `KATRA_JOB_STORE` | `memory`, `sql` | Required. |
| `KATRA_OBJECT_STORE` | `filesystem`, `s3`, `gcs` | Required by `sql`. Refused by `memory`. `gcs` needs the `gcs` extra. |
| `KATRA_DATABASE_URL` | `sqlite+aiosqlite:///<path>`, `postgresql+asyncpg://<user>@<host>:<port>/<database>` | Required by `sql`. A URL that holds a password stops the startup. |
| `KATRA_DATABASE_CREDENTIALS` | `password`, `iam` | Required for PostgreSQL. Refused for SQLite. |
| `KATRA_DATABASE_PASSWORD_FILE` | the path of a file that holds the password | Required by `password`. The only way to give the password. Refused by `iam`. |
| `KATRA_DATABASE_IAM` | `rds`, `cloudsql` | Required by `iam`. Refused by `password`. `rds` needs the `aws` extra, and `cloudsql` needs the `gcp` extra. |
| `KATRA_DATABASE_REGION` | an AWS region that matches `[a-z0-9-]{1,32}`, for example `eu-west-1` | Required by `rds`. Refused by `cloudsql` and by `password`. |
| `KATRA_DATABASE_CA_FILE` | the path of a PEM file of CA certificates | Optional, for PostgreSQL. Unset trusts the system CA bundle. |
| `KATRA_OBJECT_ROOT` | an absolute path to a directory | Required by `filesystem`. |
| `KATRA_OBJECT_BUCKET` | the name of a bucket: 3 to 63 lower-case letters, digits, `.` and `-`, with a letter or a digit at each end. `gcs` also accepts `_` | Required by `s3` and `gcs`. |
| `KATRA_OBJECT_REGION` | the name of a region, which matches `[a-z0-9-]{1,32}` | Required by `s3`. Refused by `gcs`. |
| `KATRA_OBJECT_ENDPOINT` | `https://`, a host and an optional port | Optional for `s3`. Unset selects the AWS endpoint of the region. Any other URL stops the startup. Refused by `gcs`, which always uses `https://storage.googleapis.com`. |
| `KATRA_OBJECT_ADDRESSING` | `virtual`, `path` | Optional for `s3`. The default is `virtual`. Refused by `gcs`. |
| `KATRA_OBJECT_CREDENTIALS` | `iam`, `api_key` | Required by `s3` and `gcs`. On `gcs`, `iam` accepts only the metadata server identity of Cloud Run, GKE Workload Identity or GCE, and `api_key` reads a service account key file. |
| `KATRA_OBJECT_ACCESS_KEY_ID_FILE`, `KATRA_OBJECT_SECRET_ACCESS_KEY_FILE` | a path to a file | Required by `api_key` on `s3`. Refused by `iam` and by `gcs`. |
| `KATRA_OBJECT_SERVICE_ACCOUNT_KEY_FILE` | a path to a service account key file | Required by `api_key` on `gcs`. Refused by `iam` and by `s3`. |
| `KATRA_RETENTION_DAYS` | a whole number of days from 1 to 36500 | Optional. Unset keeps every job. See [Retention](HTTP-API.md#retention). |
| `KATRA_AUDIT_RETENTION_DAYS` | a whole number of days from 1 to 36500 | Optional. The default is `365`. See [Audit retention](HTTP-API.md#audit-retention). |

A SQLite database runs in WAL mode, so an open read never keeps a write from
its commit ([ADR 0158](adr/0158-the-sqlite-job-store-runs-in-wal-mode.md)).
A database that cannot take WAL mode, such as a file on a network file
system, stops the startup. A connection waits 30 s for the write lock.

While a connection is open, SQLite keeps two more files beside the database
file: the `-wal` file and the `-shm` file, for example `jobs.db-wal` and
`jobs.db-shm`. They have the owner and the mode of the database file, `0600`.
A committed write can stay in the `-wal` file until SQLite moves it into the
database file. So a copy of the database file alone can miss the write. To
back up the database while the service runs, use
`sqlite3 jobs.db ".backup <copy>"`. To copy the files, stop the service
first, then copy the three files together.

### Network settings

The first-run app reads these variables from the process environment only
(ADRs 0141, 0154, 0177). The Settings page shows each one read-only with its
source, and a save refuses it. A change takes effect at the next start.

| Variable | Values | Rule |
| --- | --- | --- |
| `KATRA_PUBLIC_ORIGIN` | `http://localhost:<port>`, or `https://`, a DNS name and an optional port | Optional. The default is `http://localhost:<KATRA_PORT>`. Nothing may follow the host and the port: no path, no `/`, no query. An `http` origin needs the host `localhost`. An `https` origin needs a DNS name, not an IP address, because a passkey cannot belong to an IP address. |
| `KATRA_BIND` | an IP address, for example `127.0.0.1` or `0.0.0.0` | Optional. The default is `127.0.0.1`. |
| `KATRA_PORT` | a whole number from 1 to 65535 | Optional. The default is `8000`. The app listens on this port. |
| `KATRA_TLS_CERT_FILE` | the path of a PEM certificate file | Set it with `KATRA_TLS_KEY_FILE`. The certificate must name the host of the origin. The origin must be `https`. |
| `KATRA_TLS_KEY_FILE` | the path of the PEM key file of the certificate | Set it with `KATRA_TLS_CERT_FILE`. The key must match the certificate and must have no password. The key file is a secret file: see [File permissions](#file-permissions). |
| `KATRA_TLS_TERMINATION` | `app` or `platform` | Optional. The default is `app`. `platform` states that a platform in front of the app, such as Cloud Run, terminates TLS. It needs an `https` origin, and it refuses `KATRA_TLS_CERT_FILE` and `KATRA_TLS_KEY_FILE`. The check strips white space and ignores the case. Any other value stops the start. |
| `KATRA_TRUSTED_PROXIES` | addresses and networks, separated by commas, for example `10.0.0.0/8,192.0.2.7` | Optional. The default is an empty list. `0.0.0.0/0` and `::/0` stop the start. |

The Public Origin is the address that people open. The bind and the port are
where the app listens. The app accepts a request only when its `Host` header
names the host of the origin. `GET /healthz` answers with no credential and
under any host, so a platform's health check works. No forwarded header sets
the scheme or the host.

A value that the check refuses stops the start, and the log line names the
setting. The start refuses an `https` origin on a bind that is not a loopback
address unless the app serves TLS itself, so the hop from a proxy to the app
is TLS too. `KATRA_TLS_TERMINATION=platform` is the one exception: see
**A platform that terminates TLS** below. An `https` origin on a loopback
bind can run plain `http` behind a proxy on the same host. The start refuses
an `http` origin with `KATRA_TLS_CERT_FILE` or `KATRA_TLS_KEY_FILE`, because
the browser then opens `http` and the app serves only TLS. An `http`
`localhost` origin on `0.0.0.0` is allowed, because a container needs it.
The start then logs a warning: publish the port on `127.0.0.1` only, or set an
`https` origin. The app cannot see on which host addresses Docker publishes
the port. The start also writes an info line that names the bind, the port
and the origin.

**A platform that terminates TLS.** Some platforms, such as Cloud Run,
terminate TLS in front of the container, send plain `http` into it, and need
a bind of `0.0.0.0`. For such a platform, set
`KATRA_TLS_TERMINATION=platform` with the `https` origin and no certificate
file or key file. The app then serves plain `http` on its bind, and the start
logs a warning that names `KATRA_TLS_TERMINATION`, the bind and the port.

On a normal server, `platform` exposes plain `http` on the network. Set it
only where the platform is the only path to the port. The hop from the
platform into the container is then plain `http` in the container, and
ADR 0177 records it as an exception to ASVS 12.3.3. Before you use it, find
out how the platform protects that hop. On a loopback bind, `platform` changes
nothing, because an `https` origin on a loopback bind already runs plain
`http`.

| Public Origin | Bind | `KATRA_TLS_TERMINATION` | Certificate or key file | Start |
| --- | --- | --- | --- | --- |
| `http` | loopback | `app` | none | passes |
| `http` | not loopback | `app` | none | passes, and logs a warning |
| `http` | any | any | one or both | stops |
| `http` | any | `platform` | any | stops |
| `https` | loopback | `app` or `platform` | none | passes, with plain `http` |
| `https` | not loopback | `app` | none | stops |
| `https` | any | `app` | both, and they match the host | passes, with the app's own TLS |
| `https` | any | `app` | one only, or a pair that does not match | stops |
| `https` | any | `platform` | one or both | stops |
| `https` | not loopback | `platform` | none | passes, with plain `http`, and logs a warning |

The app serves TLS 1.2 or later. A new certificate takes effect at the next
start. Each browser that opens the app must trust the certificate, because a
browser refuses a passkey on a page with a certificate warning. Each response
of an `https` origin carries
`Strict-Transport-Security: max-age=31536000; includeSubDomains`, with no
`preload`.

**Set the final origin before the setup.** A passkey belongs to the host of
the origin. When the host changes, each passkey of the replaced host stops: it
does not log in and does not count as an administrator. To recover after a
change of the host:

1. Set `KATRA_RECOVERY` to a number larger than the last one, and start the
   app. The start writes a new Setup Code link to the log, with its expiry.
2. Open the link on the new origin and make the new administrator account.
   After the expiry of the code, start the app again with a larger number.
3. Give each other passkey account a Link Code, so that each person registers
   a passkey on the new host.

An account and its work stay through the change.

**A proxy in front of the app.** The rate limit counts each client address.
Behind a proxy, list the proxy in `KATRA_TRUSTED_PROXIES`, and make the proxy
append the address of its peer to `X-Forwarded-For`. The app reads that header
only from a listed peer, and takes the rightmost address that is not a listed
proxy. Without the list, the app counts the proxy as one client.

- nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`
- Caddy and Traefik append the address by default.

Make the proxy keep the `Host` header of the request too, because the app
refuses a request whose `Host` header names another host. nginx sends the host
of `proxy_pass` by default, so set `proxy_set_header Host $http_host;`.

The [HTTP app](HTTP-API.md) reads `KATRA_TRUSTED_PROXIES` too, for the rate
limit of `/v1`. Run it with `uvicorn --no-proxy-headers`, so that `uvicorn`
does not read the forwarded headers.

### The Setup Code

A start with no administrator that can log in opens the setup with a Setup
Code. `KATRA_SETUP_CODE` sets the code, with at least 32 characters. Without
it, each such start makes a random code and writes its link to the log.

- **A code works for 24 hours** after the start that opened it, and the log
  line gives the expiry. After that, `/setup` asks for a restart. A restart
  with no administrator that can log in makes a new random code, or gives the
  value of `KATRA_SETUP_CODE` 24 hours more.
- **A code works only while no administrator can log in** on the host of the
  Public Origin. When an administrator can log in, the setup is closed, and
  the next start deletes the stored digest of the code.
- **A recovery is the one exception.** A start with a `KATRA_RECOVERY` number
  larger than the last one opens a code that works for its 24 hours also while
  an administrator can log in. While one can, a restart with the same number
  keeps that code, and after its expiry only a larger number opens a new one.

### Bearer auth

The [HTTP app](HTTP-API.md) reads no variable to check a bearer token. It
reads the OIDC rows of the `identity_sources` table in the job store, and it
serves only a Machine Account. [Bearer auth](HTTP-API.md#bearer-auth) in the
HTTP API guide lists the columns that set the check and the accepted signing
algorithm.

## Input limits

Bounds enforced before or during analysis:

| Limit | Value | Where |
| --- | --- | --- |
| `max_source_bytes` | 100 KiB (UTF-8), total across all sources | Rejected at both entry points; deployment config. |
| `max_sources` | 10 | Rejected at both entry points; deployment config. |
| `max_owner_files` | 100 Owner Files per owner | Rejected at the upload to Files; deployment config. |
| `max_controls` | 50 Controls per owner | Rejected at the save of a Control; deployment config. |
| `job_deadline_ms` | 900 s per job, wall clock | `failed` at the deadline; deployment config. |
| `max_active_jobs` | 3 jobs in flight per owner | `429` at submission; deployment config. |
| `install_running_jobs` | 10 running jobs across every account | `queued` at submission, and started when a place is free; deployment config. |
| Source `label` | 200 characters, single-line, unique per job | Rejected as a malformed source. |
| `MAX_SYSTEM_NAME_CHARS` | 200 | Rejected by the engine / API. |
| `MAX_ELEMENTS` | 150 | A larger model is a `too-many-elements` [rejection](Report-Schema.md). |
