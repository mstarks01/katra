# HTTP API

The `/v1` job API is the decoupled surface for a front end. It is async:
submit text, get a job handle, poll or stream until the report is ready. For an
in-process integration prefer [`Engine`](Integration-Guide.md) — it drives
the same pipeline without the job/auth/polling machinery.

Build the app with `create_app()`; every seam is injectable, defaulting to
production wiring.

With no injected Deployment and no injected runner, the app builds its
Deployment from the settings rows of its job store (ADR 0153). The Settings
page of the web app saves these rows, and the process environment overrides
each row. Each request reads the settings revision with its token check, and a newer revision
builds the Deployment again, once. A first build that fails stops the start. A
later revision that does not build refuses each new job with a `503`, and the
error line names the host name and the setting.

The app reads each stored vendor key with the secret key, and it never makes a
secret key. Set `KATRA_SECRET_KEY_FILE`, unless the app shares the settings
directory of the web app. Only a start of the web app changes the key (see
[Configuration](Configuration.md#the-secret-key)).

```python
from katra import create_app

app = create_app()  # configured store, real pipeline, token checks by source
```

Serve it with `uvicorn --factory katra:create_app --no-proxy-headers`. The
flag stops `uvicorn` from reading `X-Forwarded-For` and `X-Forwarded-Proto`,
so only `KATRA_TRUSTED_PROXIES` decides the client address of the rate limit
(see [Network settings](Configuration.md#network-settings)).

See [Bearer auth](#bearer-auth) for the identity sources that `/v1` trusts,
[Configuration](Configuration.md) for the
[`KATRA_JOB_STORE`](#job-storage) backend
selection, and the
[credentials](Configuration.md#provider-environment) for whichever model vendor
each tier uses.

## Auth

Every `/v1` route requires a bearer credential: an **API Key**, or a JWT
(RS256, verified against the issuer, audience and JWKS of the OIDC source row
of its issuer). See [Bearer auth](#bearer-auth) below.
Job reads are **owner-only**: a request from
anyone but the job's owner gets `404`, not `403`, so job IDs cannot be probed
for existence. Rejection detail is generic on purpose. Only `key-expired` and
`source-off` name a cause, and only for a valid credential. The log holds the
reason of each other refusal.

An API Key, or a token's source and `sub` claim, names one **Machine
Account**. The Account's owner ID owns each job (ADR 0146). The service
creates no Principal and no Account. A valid token with no Account gets
`403`, and the service stores nothing about it. A valid token of a person's
Account gets `403` and a `credential_refused` Audit Record.

## Routes

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/jobs` | Submit an ordered list of sources; returns a job handle. `429` when this token is already at its [concurrency ceiling](#how-many-jobs-you-may-run-at-once). |
| `GET` | `/v1/jobs/{id}` | Poll: status, per-node progress, timestamps. Never the report. |
| `DELETE` | `/v1/jobs/{id}` | Delete a job that has ended; `204`. `409` where the job is queued or running. See [Deleting a job](#deleting-a-job). |
| `GET` | `/v1/jobs/{id}/events` | The same progression as Server-Sent Events; resumable via `Last-Event-ID`. |
| `GET` | `/v1/jobs/{id}/report` | The full [report](Report-Schema.md) once completed; `409` before, and `409` if the report is withheld (below). |
| `POST` | `/v1/account/link` | Bind the identity of an OIDC token to a Machine Account with a Link Code; `201`. See [Link an OIDC identity](#link-an-oidc-identity). |
| `GET` | `/healthz` | Unauthenticated liveness probe. |

Errors are RFC 9457 `application/problem+json`.

### When the report is withheld

The service can still refuse a completed job's report. Before it serves the report, it
checks the run's **fingerprints** — a per-node hash of the model build that
answered plus that tier's decoding parameters — against the list this deployment
has **blessed** (approved by a measured run, in
`config/blessed-fingerprints.toml`). Two cases refuse with `409`:

- the run is **uncertified** (a fingerprint isn't blessed) *and*
  `KATRA_REQUIRE_CERTIFIED` is set — off by default;
- the run is **unexercised** (a tier the graph declares produced no fingerprint
  at all) — always refused, and not reachable on a run that produced a report.

These refusals are a rule of the HTTP surfaces only. The in-process
`Engine.analyze` returns the report with its certification, because its caller
is trusted code.

The problem body names the unblessed nodes and their hashes, and the tiers that
went unexercised. It never includes the analysis. The job itself stays
`completed` — withholding refuses the delivery, not the work, because the
fingerprints that show what drifted live inside the report. Nothing about this
appears in `GET /v1/jobs/{id}`; it is operator-facing only. See
[Architecture](Architecture.md#provenance-and-certification).

### A job from an older schema version

Each job stores the [`schema_version`](Report-Schema.md) of the service that
created it. A new version can change a shape that the service cannot parse in
an older record, and no migration rewrites a stored job.

`GET /v1/jobs/{id}`, its events, `DELETE /v1/jobs/{id}` and
`GET /v1/jobs/{id}/report` serve a job of any version. These routes parse no
part of the job that the version covers: the sources, the checkpoint, the
resumption and the report. The report route returns the report as the service
stored it, so read its own `schema_version`. A job that is not yours reads as `404`, never as `409`.

A job can also hold a stored value that the service no longer lists, such as
a removed issue code, status or event kind. Such a job is unreadable, as a
job of another version is ([ADR 0095](adr/0095-a-stored-part-that-does-not-parse-makes-a-job-unreadable.md)).
`GET /v1/jobs/{id}` returns it with the status `unreadable`, the times, and
no progress. Its events, its report and each route above return `409`, so a
report whose certification does not parse is never served.
An unreadable job has ended, whatever its stored status. It takes none of
your in-flight slots, `DELETE /v1/jobs/{id}` deletes it, and the
[retention sweep](#retention) deletes it.

### Deleting a job

`DELETE /v1/jobs/{id}` deletes a job and returns `204` with no body. Only the
**Owner** can delete a job, and only a job that has ended: a job in a terminal
status (`completed`, `failed`, `rejected` or `stopped`), or an [unreadable
job](#a-job-from-an-older-schema-version). A `queued` or `running` job returns
`409`, and the job stays as it is. A job that is not yours, a job that does not
exist and an ID that is not `job-` with 32 lowercase hex digits all return the
same `404`. The service checks the ID before it looks for the job.

The delete removes the content of the job: its sources, its report, its
checkpoint and its events. Each route then
returns `404` for the job. The service keeps a usage row for the job, which no
route reads (ADR 0066). The row holds the owner ID, the creation time, the
tokens, the status and the parent job ID. So a deleted job still counts toward
the rate and the token [budgets](#how-much-you-may-consume-over-time). No new
job can take the ID of a deleted job.

On the `sql` store, the delete changes the job row into the usage row in one
transaction, and then deletes the objects. When the object store does not
delete an object, the route still returns `204`. The service log gets a
warning with the key of the object, and the
[orphan sweep](#orphan-objects) removes the object later.

Each delete writes one line to the service log. The line names the job ID, the
owner ID, the cause and the number of stored objects that the delete removed.
The cause is `owner` for a delete through this route and `retention` for a
delete by the [retention sweep](#retention). The cause is `workspace` for a
delete by the bound of the [web app](Web-App.md#where-the-runs-are-kept). The
line holds no content of the job.

## Lifecycle

```mermaid
flowchart LR
    queued([queued]) --> running([running])
    queued -- the service cannot run it, or its account is disabled --> failed
    running -- report produced --> completed([completed])
    running -- validity gate refused the input --> rejected([rejected])
    running -- internal error or service restarted --> failed([failed])
    running -- a person stopped it --> stopped([stopped])

    classDef live fill:#f1f5f9,stroke:#64748b,stroke-width:1.5px,color:#0f172a
    classDef good fill:#dcfce7,stroke:#16a34a,stroke-width:1.5px,color:#052e16
    classDef bad fill:#fee2e2,stroke:#dc2626,stroke-width:1.5px,color:#450a0a
    class queued,running live
    class completed good
    class rejected,failed,stopped bad
```

- `completed` — the report is available at `/v1/jobs/{id}/report`.
- `rejected` — the input failed the validity gate; the poll response carries the
  `validation_issues` (see [Report-Schema](Report-Schema.md)).
- `queued` — the job waits for a free place in the install limit on running
  jobs (ADR 0142). When a place is free, the service starts the oldest
  queued job that `/v1` submitted, also after a restart. Where an older job
  of the web app waits, the service leaves the place to the web app for up
  to 15 seconds and one claim interval of 5 seconds. The web app normally
  starts its job at its next claim. While the web app does not run, this
  wait comes back after each pass-over of 15 seconds. A
  job that the web app submitted waits for the web app. The
  job deadline starts when the job takes its place, so the wait does not
  count.
- `failed` — the run stopped on an error. The `error` holds a generic
  message. Where a model call failed, the answer of a model node ended the
  run, the job deadline stopped the run, a critic did not reconcile after
  its one re-ask, a framework drafted more than its critic reviews, or the
  service failed the job without a run of it,
  `failure` holds the kind and no text of the provider or the model. The `kind` is one of `network`, `timeout`, `invalid_request`,
  `input_too_large`, `model_not_served`, `authentication`, `quota_exhausted`, `throttled`, `unavailable`, `unknown`,
  `truncated`, `content_filter`, `empty_answer`, `invalid_answer`,
  `unmatched_rows`, `deadline`, `critic_unreconciled`, `critic_batch_limit`,
  `join_roster_limit`, `join_flow_limit`, `join_input_limit`,
  `section_answer_invalid`, `section_answers_invalid`, `join_answer_invalid`,
  `service_restarted`, `never_started` and `account_disabled`. For a failed
  model call or answer, the `place` names the `binding`, the `vendor`, the
  `model`, the endpoint `host`, the saved `location` where the vendor row has
  a location or a region, and, where the call has one, the graph `node`. A
  failed answer always names its `node`. A `deadline` failure has no `place`. A
  `critic_unreconciled` failure has no `place`, and names the `framework` and
  the graph `node` of the re-ask, for example `recritic_stride`. A
  `critic_batch_limit` failure has no `place`, and names the `framework`, the
  graph `node` of the critic, for example `critic_stride`, and the
  `draft_count`. The three join limits have no `place`: the sections of a
  long text named more elements (`join_roster_limit`) or more data flows
  (`join_flow_limit`) than one join reads, or the join input is above the
  input limit of the model of `extract` (`join_input_limit`). The three
  merge failures have no `place`: the answer of one section gave no model,
  also after its re-ask (`section_answer_invalid`); more section answers failed
  than the re-asks of one job, the section answers merged into no model, or
  the merge named another count of units than the calls of `assert`
  (`section_answers_invalid`); or the answer of the join call gave no model
  (`join_answer_invalid`). An `unmatched_rows` failure names the `place` of
  `extract`: the rows of its diagram batches do not answer each part once,
  or give no model of the diagrams.
  A job that
  is `running` when the service stops also fails, at the next startup, as
  `service_restarted`, with the message "the service restarted during the
  analysis; submit the job again". The service never runs it again on its
  own, because that is a second paid run that nobody submitted. The job
  keeps its full token charge.
  A `queued` job that the service cannot run fails as `never_started`, and
  one whose account an administrator disabled fails as `account_disabled`.
  Each fails with a message that it never started, has no `place`, and
  settles to zero tokens.
- `stopped` — a person stopped the run in the first-run app. The job holds
  no report and no error, and it keeps its token reservation. `/v1` has no
  route that stops a job
  ([ADR 0109](adr/0109-a-person-can-stop-a-run-and-the-job-ends-stopped.md)).
- `unreadable` — only in the poll response, never a stored status. The job
  holds a stored value that this service no longer lists. See
  [A job from an older schema version](#a-job-from-an-older-schema-version).

The status type also holds `awaiting-answers`: the status of a web app job
that waits for answers. A `/v1` job never reaches it, because `/v1` refuses
`"questions": true` (see [Questions and links](#questions-and-links)).

This mirrors the engine's three outcomes; the HTTP layer adds the queue,
ownership, and delivery around them.

## Submit and poll

```http
POST /v1/jobs
Authorization: Bearer <jwt>
Content-Type: application/json

{
  "sources": [
    {"kind": "description", "label": "Architecture note",
     "text": "Customers sign in and place orders..."},
    {"kind": "transcript", "label": "Kickoff call, 14 May",
     "text": "Ana: the orders DB is Postgres. Bob: I think it's 13."}
  ],
  "frameworks": [{"name": "stride"}],
  "system_name": "Orders"
}
```

`frameworks` is **required and non-empty**, and names which security frameworks
this job is analysed under. There is no default: a contract that picked one for
you would mean two different things on two deployments, and a job that silently
analysed fewer frameworks than it asked for is worse than one that refused. Each
entry is `{name, options}`, where `options` defaults to `{}` on the envelope and
the named package's own model decides what it needs — so a framework requiring a
job-level value rejects a submission that omits it, naming the field. Which
names a deployment carries is its `config/frameworks.toml`; an unknown one is
refused on the input ladder, before a job record exists and before anything is
billed.

The report answers exactly this set, one block per framework, in this order.

Each source is `{kind, label, text}`. `kind` is `description`, `transcript` or
`diagram`, and selects the guidance extraction reads the text under. A
`diagram` source holds Mermaid text, and its first diagram line must start
with `flowchart`, `graph` or `architecture-beta`. Blank lines, `%%` comments
and front matter come before it. A diagram of another type is refused with
`422` (ADR 0120). The service reads the diagram with Mermaid's own parsers,
and the validity gate then requires an element for each node and a flow for
each edge. A diagram with a syntax error is read as text (ADR 0121). Where
each source is a diagram that the parsers read, the service writes each
element and flow from the structure. A model then decides only what the
structure does not state, such as the type of each node and which groups are
trust zones (ADR 0173). The service refuses with `422` a job whose diagrams
need more elements than one System Model holds, and such a job whose nodes,
groups and edges together pass 300. It also refuses a diagram with a node
whose label has no ASCII letter or digit, and the message names the node. A
third kind,
`answers`, is a source that the service composes from the answers of a web
app job; `/v1` refuses a submission that sends one itself. A source carries no `owner_file_id`: only the
web app sets it, on the copy of a file from its Files section, so a submission
that sends one is refused with `400` (ADR 0119). A source carries no `reading`
either: only the web app sets it, on a `diagram` source that it writes from a
person's confirmed reading of an image, so a submission that sends one is
refused with `400` (ADR 0162). In a report, such a source's entry in
`input.sources` carries `image`: the SHA-256 of the image and the model that
read it (ADR 0164). `label` is yours: it
must be unique within the job, at most 200 characters and single-line, and it
is the key that the `label` of every element citation in the report names, so
pick something you
will recognise. Order is presentation only — **sources carry equal weight**, and
an earlier one does not override a later one. A single-source job is a
one-element list.

The service takes **text only**. Decode `.vtt`, `.docx` or a meeting-tool export
to text before submitting; there is no multipart upload and no file parsing.

The service removes each emoji from the text of each source before it
stores the source. An emoji goes with its selectors, its skin-tone modifiers,
its joiners and the other parts of its sequence, and one sequence counts as
one emoji. An emoji is each character with the Unicode property `Emoji`,
such as U+2194 (↔) or U+2764 (❤), but not the characters that the service
keeps: `#`, `*`, the digits 0 to 9, © (U+00A9), ® (U+00AE) and ™ (U+2122).
A kept character followed by U+FE0F or U+20E3 is an emoji too, and goes.
The service refuses a source of only emoji with `400`, because the removal
leaves no text.

```json
201 Created
Location: /v1/jobs/job-ab12...
{"job_id": "job-ab12...", "status": "queued", "removed_emoji": 0}
```

`removed_emoji` is an integer: the count of emoji that the sources lost.

Then `GET /v1/jobs/job-ab12...` until `status` is terminal, or subscribe to
`GET /v1/jobs/job-ab12.../events`.

### Questions and links

**`/v1` asks no questions.** A Machine Account is a program, and no person
answers its questions (ADR 0146). So `POST /v1/jobs` refuses
`"questions": true`, any `answers_from` and a `links` list that is not empty
with `422`. `questions` must be a JSON boolean, so the service also refuses
`"yes"`, `1` or `"on"` with `422`. A `/v1` job never pauses for answers, and
its report asks no questions. The web app asks the questions of an analysis,
and takes its link answers, answers, amendments and corrections: see
[Questions and answers](Web-App.md#questions-and-answers).

### What a submission is rejected for

Bounds are this deployment's; [Input limits](Configuration.md#input-limits)
lists the shipped values. They are counted in **UTF-8 bytes**, not tokens, so what you may submit does not change
when a deployment changes vendor. Shape is checked before size:

| Status | Cause |
| --- | --- |
| `422` | A source is malformed: unknown `kind`, missing or over-long `label`, empty `text`, an unknown field. |
| `422` | A `label` carries a control, bidi or zero-width character. A label is a citation key rendered as chrome beside the text it names, so a character that renders as something other than what it is can misrepresent the report. Rejected rather than stripped: a label is bounded but never rewritten, so repairing one would cite something you did not submit. Line breaks are refused for the same reason. |
| `400` | `sources` is present but empty. |
| `400` | A source holds only emoji. The service removes each emoji, so no text remains. |
| `400` | A source has `kind` `answers` and the label `Answers to link questions`. The service composes that source from the answers of a web app job. |
| `422` | A text field of the body, such as a source `text`, a `label` or the `system_name`, holds a surrogate code point (U+D800 to U+DFFF), such as the JSON escape `"\ud800"` alone. Such a text is not valid Unicode, and no UTF-8 text holds it. The error names the field. The service refuses the text and does not replace the code point. |
| `422` | A source has `kind` `answers` with any other label, or another `kind` with the label `Answers to link questions`. Only the answers source carries that label. |
| `422` | `questions` is `true`, `answers_from` is present, or `links` is not empty. A Machine Account's job takes no answer (ADR 0146). |
| `422` | `frameworks` is missing or empty. The message for an empty list says that a job must select at least one framework. There is no default, so an omitted selection is a malformed submission rather than an implied one. |
| `422` | `frameworks` names a framework this deployment does not carry, or names one twice. The message names it; order carries nothing, so a repeat is a mistake rather than a preference. |
| `422` | `frameworks` names a framework that a Framework Restriction keeps from the Machine Account (ADR 0148). The answer is the one of a framework that the deployment does not carry, and the message lists only the frameworks that the account can run. An administrator puts the account, or a Team that holds it, in the audience. |
| `422` | The body has a `controls` key or a `control_scopes` key. Only the web app applies Controls, so a `/v1` job holds no Controls and its report has no Controls section (ADR 0127). |
| `422` | Two sources share a `label`. Refused at any size — a label is a citation key, so a repeated one leaves every excerpt naming it ambiguous. The message names the repeated labels. |
| `422` | A diagram's reading is larger than this deployment allows for a diagram of its size, or Mermaid's parser needs more than 30 s for all diagrams of the job. The message names the slowest diagram, or the bound in bytes of structure for each byte of diagram (ADR 0156). |
| `422` | A prompt of the job is larger than the input limit of a model that the job runs on. The message names the model setting and its limit. Two bytes count as one token (ADR 0156). |
| `413` | More sources than the deployment allows. The message names the count and the limit. |
| `413` | The sources total more bytes than allowed. There is no per-source cap, so the message names **no** culprit — it carries a per-label byte breakdown instead, because the overspend belongs to the sum. |

An absurdly large body is refused with `413` before it is parsed at all, by a
coarse guard derived from the byte budget. The guard covers every `POST` route,
and it runs before authentication, so an
over-sized body is refused whether or not it carries a token. It also refuses
with `413` a body that holds more than 200,000 JSON strings, lists, objects and
commas, more than 200 keys in one JSON object, or more than 20,000 keys in all.
A comma in the text of a string does not count.

The same guard limits the time of each body. A `POST` body must arrive in
10 seconds, plus 1 second for each 32 KiB of the guard: about 16 seconds
with the shipped limits. A body that does not
arrive in that time gets `408` with the detail `request body did not arrive in
time`. The web app applies the same time limit to the limit of each route.

### How many jobs you may run at once

Every rejection above is about the submission. One is about **you**: a token may
hold only `max_active_jobs` jobs in flight — `queued` plus `running`. The count
includes the jobs that your account starts in the web app, and a Limit
Override on your account can replace the number. An
[unreadable job](#a-job-from-an-older-schema-version) is not in flight.
[Input limits](Configuration.md#input-limits) gives the shipped value.

A submission that passes every bound while the whole install runs
`install_running_jobs` jobs gets `201` with the status `queued`. The service
starts it when a place is free. The response names no other account and no
count ([The install limit](Configuration.md#the-install-limit)).

| Status | Cause |
| --- | --- |
| `429` | This token is already at its ceiling. The message names your current count and the limit. |
| `503` | The deployment cannot run an analysis, for example because a provider credential is missing. The message names no setting; the operator reads the cause in the service log. The service creates no job. |

This one is checked **after** the table above, so a submission that breaches a
size rung *and* sits on the ceiling gets the rung's status rather than `429`.
The ceiling is enforced by the same store operation that creates the job, which
is what makes a burst unable to overshoot it, and that operation needs the job —
so the payload is checked first. Both answers refuse the request either way.

A submission past the ceiling is **refused, not queued**. Each accepted job fans
every selected framework's lane agents out in parallel on the strongest model
tier, so a queued job
holds your place in the deployment's provider quota just as a running one does;
only a refusal sheds the load. No `Retry-After` is sent, because what clears the
ceiling is a job of yours reaching a terminal state rather than the passage of
time — poll or subscribe to the jobs you have, then resubmit. The count is not
a rate: nothing accrues over a window, and finishing a job immediately buys the
next one. See [ADR 0007](adr/0007-per-caller-concurrency-ceiling.md).

### How many event streams you may hold open

An account may hold at most 8 streams from `GET /v1/jobs/{id}/events` open
at once, over all the jobs it reads. A stream stays open until its job reaches a terminal
state, the service cannot read the job, or you close it, so a ninth stream
gets `429`. Close a stream, or wait for
its job to end, and open the next one.

An open stream reads its token again before each batch of events, and at
least every 30 seconds while no event comes. So a revoke, an expiry or a
disable closes an idle stream within 30 seconds.

### How much you may consume over time

The count is not a rate, so the ceiling bounds no spend: one token that submits
serially, letting each job finish before the next, stays under it forever. Three
further bounds close that, over a rolling window the deployment sets
(`budget_window_seconds`; [Resilience](Configuration.md#resilience) gives
the shipped value):

| Status | Cause |
| --- | --- |
| `429` | You have started too many jobs in the current window (`max_jobs_per_window`). |
| `429` | You have committed too many tokens in the current window (`max_tokens_per_window`). |
| `429` | The deployment is at its own limit across every caller (`global_max_tokens_per_window`). |

Each message names what clears it. The first two clear as the window rolls past
your earlier jobs; the third is a deployment-wide bound that nothing you do
clears, and it deliberately tells you nothing about any other caller.

**The budget is in tokens, not currency.** A job reserves an estimate at
admission — its rendered sources times every model call its framework
selection implies, plus the instruction of each model node, plus the evidence
text of its Controls for the critic and its re-ask (see
[Configuration](Configuration.md)) — and that reservation is replaced by the measured usage the
moment the job reaches a terminal state. The estimate over-counts on purpose,
because a bound that must hold before anything is spent has to err upward; a job
that reserved a lot and cost little frees the difference as soon as it finishes.
A job that failed before anything measured it keeps its whole reservation. The
model calls it made before it failed were still paid for.

The window is **rolling**, not aligned to a clock boundary: a fixed hourly window
would let a caller spend a full allowance at 10:59 and another at 11:00.

An edge or gateway that already meters per caller should keep doing so. These
bounds are the backstop behind it, and a provider-side spend limit is the
backstop behind them both — see
[Configuration](Configuration.md#the-per-window-budgets).

## Bearer auth

These rules apply to the `/v1` API only. The in-process engine uses none of
them. `/v1` serves only a **Machine Account** (ADR 0146). Each `/v1` route
needs a valid bearer credential in `Authorization: Bearer`, except
`GET /healthz`. A credential that starts with `katra_api_` is an API Key; each
other credential is a JWT (ADR 0151).

### API Keys

An administrator makes a Machine Account and its API Keys on the Accounts and
Teams page of the web app. A key is `katra_api_` and 52 lowercase base32 characters, 256
random bits. The page shows a new key once. The service stores only the
SHA-256 of the key and its last 4 characters as a hint, and writes no key to a
URL, a cookie or a log line.

A Machine Account holds at most 2 keys, so a program can move to a new key
before an administrator revokes the first key. Each key expires 30, 90 or 365
days after the administrator makes it. The Accounts and Teams page lists each valid key
that expires in the next 14 days.

| Key | Answer |
| --- | --- |
| An unknown key, or a revoked key | `401`, the same answer as a token that does not verify. The address counts against the rate limit. |
| An expired key | `401` with the detail `key-expired`, and a `credential_refused` Audit Record. The address counts against the rate limit. |
| A key of a disabled Account | `403`, with a `credential_refused` Audit Record. |
| A valid key | The route runs. The first use of the key writes an Audit Record; each later use writes one log line. |

A submission that a disable reaches after the token check gets the same `403` and no Audit Record.

### OIDC tokens

The service checks a token against the OIDC **Identity Source** of the
token's `iss` claim. The source and the `sub` claim name a **Principal**, and
the Principal links to one **Account**. The Account's owner ID owns each job,
never the `sub`. `/v1` never makes a Principal or an Account.

| Token | Answer |
| --- | --- |
| A token that does not verify | `401`. The address counts against the rate limit. |
| A valid token of a source that is off | `401` with the detail `source-off`. The address counts against the rate limit. A token that does not verify gets the plain `401`, so only a valid token learns the cause. |
| A valid token whose Principal has no Account | `403`, with a message to ask an administrator. The service stores nothing about it. |
| A valid token of a person's Account, or of a disabled Account | `403`, with the same message, and a `credential_refused` Audit Record. |
| A valid token of a Machine Account | The route runs. The first use of the Principal writes an Audit Record; each later use writes one log line. |

A submission that a disable reaches after the token check gets the same `403` and no Audit Record.

Each key and each Principal stores the time of its last use, to the
minute. A use writes the time only where the stored one is a minute old or
older.

The rate limit counts refused credentials for each client address in a sliding
window of 10 minutes. The 31st refused credential gets `429` with
`Retry-After`, and the refusal that fills a window writes one summary Audit
Record. A request with no bearer credential gets `401` and does not count.
The limit runs before the credential check, so a request with no bearer
credential from an address that the limit holds gets `429` too.
An IPv6 address counts by its `/64`.

### The sources that `/v1` trusts

The verifier reads each `oidc` row of the `identity_sources` table that has an
API audience. A new source is off at its save, and an administrator turns it
on. These columns of the row set the check:

| Column | Purpose |
| --- | --- |
| `issuer` | The expected `iss` claim: the issuer URL of the identity provider. |
| `api_audience` | The expected `aud` claim: the identifier of the API at the provider. It is not the client ID of the web login, so a web ID token does not work on `/v1`. |
| `jwks_url` | The `https` URL at which the provider publishes its signing keys. |
| `client_id` | The client ID of the web login, or none. A token whose `azp` is this ID does not work on `/v1`. |
| `enabled` | Whether `/v1` accepts the tokens of the source. A valid token of a source that is off gets `401` with `source-off`. |

A token must carry `exp`, `iss`, `aud` and `sub`, and it must be signed with
`RS256`. A `typ` header, where the token has one, must be `JWT`, `at+jwt` or
`application/at+jwt`. An `azp` claim must not be the client ID of the web
login, because a token of the web login is not a token of a program. The
service refuses any other token with one generic error, and writes the reason
to the log.

A Principal of a source links to a Machine Account through a Link Code
([Link an OIDC identity](#link-an-oidc-identity)). The
[`verify` skill](../.claude/skills/verify/SKILL.md) drives `/v1` with an API
Key.

### Link an OIDC identity

`POST /v1/account/link` binds the identity of an OIDC token to a Machine
Account. An administrator makes a Link Code on the page of the Machine
Account, which shows the bare code, and the program sends it once with its
token. Only the answer for a Machine Account holds the bare code:

```http
POST /v1/account/link
Authorization: Bearer <OIDC token of the program>
Content-Type: application/json

{"code": "<Link Code>"}
```

It is the one `/v1` route that a valid token with no Account reaches. The
token's source must be an enabled source with an API audience. A Machine
Account holds one OIDC Principal. A group mapping of the source does not
apply to the token (ADR 0146).

| Request | Answer |
| --- | --- |
| A token and a code that work | `201` with `{"linked": true}`. The code is deleted, and the next request with the token runs as the Machine Account. |
| A token that does not verify, or an API Key | `401`. The address counts against the rate limit. |
| A valid token of a source that is off | `401` with the detail `source-off`. The address counts against the rate limit. |
| A code that is unknown, used, revoked or expired, or a code of a person's account | `400`. The address counts against the rate limit. |
| A token whose identity has an account, or a Machine Account that holds its OIDC Principal | `409`. |

#### Signing algorithms

The verifier accepts `RS256` only, the algorithm that OIDC Core requires each
provider to implement. No source row widens the set, and the service never
reads it from the provider's discovery document. So an unsigned token and an
HMAC token, which an attacker can sign with the public key, both fail.

## Job storage

Required by the [`/v1` API](HTTP-API.md); the in-process engine keeps no jobs.
The API uses only the `JobStore` interface, so the backend is a deploy-time
choice.

Two settings select the backends at startup, and each one **fails closed**: an
unset or unknown value stops the startup. The service never falls back to
`memory`, and it never reads a backend value from a request. A set
`KATRA_DATABASE_*` or `KATRA_OBJECT_*` variable that the selected backend
does not read also stops the startup.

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
| `KATRA_RETENTION_DAYS` | a whole number of days from 1 to 36500 | Optional. Unset keeps every job. See [Retention](#retention). |
| `KATRA_AUDIT_RETENTION_DAYS` | a whole number of days from 1 to 36500 | Optional. The default is `365`. See [Audit retention](#audit-retention). |

### The `memory` store

The `memory` store is the `sql` store on a SQLite database and a
`filesystem` object root in a new private temporary directory. The process
removes the directory when it exits. It needs no server, but it needs the
`sql` extra, because the account tables live only in the `sql` store. A
restart loses every job, account and Session, and two instances do not share
them. Use it for a test, a demo or a development deployment.

### The `sql` store

The `sql` store keeps each job in a database, and the sources and the report
of each job in an object store (ADR 0065). A job that waits for answers, a
completed report, the events of a job and the answers that a new analysis
carries all live through a restart. Install the `sql` extra for it:

```bash
pip install 'katra[sql]'
```

The extra holds SQLAlchemy, Alembic, `asyncpg` and `aiosqlite`. The `memory`
store needs it too.

The database is PostgreSQL, or SQLite on one host.

For SQLite, give `KATRA_DATABASE_URL` an absolute path, which takes four
slashes: `sqlite+aiosqlite:////var/lib/katra/jobs.db`. A relative path
stops the startup. The database file holds the answers, the drafts and the
checkpoint of each job, so it has the rule of the object root. The
[migration step](#the-migration-step) makes a new file with mode `0600`. The
startup stops when the file is missing, is not a regular file, is owned by
another user, or is open to a group or to others. The directory of the file
has the same rule as the object root, because SQLite opens the file by its
path for each connection and keeps the `-wal` and `-shm` files of WAL mode
beside it. The startup and the migration step stop when that directory has
another owner than the service user, or a group or others can open it.
Make it with `install -d -m 0700 /var/lib/katra`. A SQLite database takes
no other database setting, and each one stops the startup.

#### PostgreSQL

For PostgreSQL, give `KATRA_DATABASE_URL` a user, a network host and a
database, for example
`postgresql+asyncpg://katra@db.internal:5432/katra`. The URL must not
hold a password or a query. A URL without a user, a network host or a
database stops the startup. A Unix socket has no TLS, and the driver fills a
missing part from the `PG*` variables of the process. Where the URL has no
port, the service uses port 5432 and does not read `PGPORT`.

Each connection uses TLS with `verify-full`: the service checks the
certificate chain of the server and its host name. No setting turns this off,
and a server without TLS refuses each connection. By default the service
trusts the system CA bundle. For a server with a private CA, set
`KATRA_DATABASE_CA_FILE` to the CA certificate. The service then trusts
that CA only. For Amazon RDS, give it the RDS `global-bundle.pem`.

`KATRA_DATABASE_CREDENTIALS` selects how the service gets the password:

- `password`: the service reads the password from the file that
  `KATRA_DATABASE_PASSWORD_FILE` names. Give the file mode `0400` and the
  service user as its owner. The service refuses a file that breaks the
  [permission rule](Configuration.md#file-permissions). It refuses a password in
  `KATRA_DATABASE_PASSWORD`, because an environment variable passes to
  each child process.
- `iam`: the deployment holds no password. `KATRA_DATABASE_IAM` names the
  provider of the token, `rds` or `cloudsql`. An extra holds the library of
  each provider. Where the library is not installed, the startup stops with a
  message that names the extra.

With `rds`, the service signs an Amazon RDS IAM token with the AWS credentials
of its platform identity. The service accepts the same identities as the `iam`
mode of the `s3` object store, and refuses the same static credentials. It
needs `KATRA_DATABASE_REGION` and the `aws` extra
(`pip install 'katra[sql,aws]'`). The database user needs the `rds_iam` role.
A token lasts 15 minutes, and the service signs a new one for each new
connection.

With `cloudsql`, the service logs in to Cloud SQL for PostgreSQL with an OAuth
access token of its service account. It needs the `gcp` extra
(`pip install 'katra[sql,gcp]'`), which the `gcs` extra includes:

- The service accepts only the identity of the metadata server
  ([ADR 0186](adr/0186-the-cloudsql-token-reads-only-the-metadata-server-identity.md)):
  the service account of a Cloud Run service, of a GKE workload or of a Compute
  Engine instance. A key file, a user login, an impersonated service account
  and Workload Identity Federation each stop the startup. So a process that
  sets `GOOGLE_APPLICATION_CREDENTIALS` cannot use this provider.
- The user in `KATRA_DATABASE_URL` is the email address of the service account
  without `.gserviceaccount.com`. Write its `@` as `%40`, for example
  `postgresql+asyncpg://katra-run%40my-project.iam@<dns-name>:5432/katra`.
- The Cloud SQL instance needs the flag `cloudsql.iam_authentication=on`, and a
  database user of the type `cloud_iam_service_account`. The service account
  needs the role `roles/cloudsql.instanceUser`. The rights on the tables are
  ordinary grants to that database user.
- The service asks for a token of the scope
  `https://www.googleapis.com/auth/sqlservice.login` only. On Compute Engine,
  the metadata server ignores that request, and the token has the access scopes
  of the instance. Give such an instance the `cloud-platform` access scope, and
  limit the service account with its IAM roles.
- On GKE, link the Kubernetes service account to an IAM service account, because
  the database user is an IAM service account. The link needs an IAM allow policy
  with `roles/iam.workloadIdentityUser` and the annotation
  `iam.gke.io/gcp-service-account`, as
  [the GKE guide](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/workload-identity)
  says.
- A token lasts about one hour. Connections share it, and the service gets a new
  one for a connection that opens less than five minutes before the token
  expires.

[Cloud Run with no database password](Configuration.md#cloud-run-with-no-database-password)
gives the commands.

The service keeps a pool of connections. The server checks a token only when a
connection opens, so an open connection stays usable after its token expires.

Admission takes the PostgreSQL advisory lock `pg_advisory_xact_lock(1525)`
in its transaction, so the service admits one job at a time. Do not use this
lock key for another purpose in the same database.

The `filesystem` object store keeps each object as a file under
`KATRA_OBJECT_ROOT`. The startup stops when the root does not exist, is not
a directory, has another owner than the service user, or a group or others
can open it. Make the root as the service user with `install -d -m 0700
/var/lib/katra/objects`.

The key of an object is `<owner-id>/<job-id>/sources.json` or
`<owner-id>/<job-id>/report.json`. A key holds only IDs that the service
generates, never a name, an email or a `sub`. The service writes the object
first and the row second, and the row holds the SHA-256 of each object. Each
read checks the digest. A changed or missing object returns `500` with no
detail, and the service log names the job ID and the owner ID. The service
writes the report of a job once.

#### The `s3` object store

The `s3` object store keeps each object in a bucket of a store that speaks the
S3 API. It uses `boto3`, which the `aws` extra holds. Install both extras:

```bash
pip install 'katra[sql,aws]'
```

When `s3` is selected and `boto3` is not installed, the startup stops with a
message that names the `aws` extra.

The service writes each object with a conditional write, `PutObject` with
`If-None-Match: *`, so a put never replaces an object. A store must refuse
that write with HTTP 412 when the key holds an object. A store that ignores
the header replaces the object with no error, and the service then cannot
keep the rule that it writes a report once. So use a store only when its
documentation confirms the header on `PutObject`.

Set these values for each provider whose documentation confirms the header:

| Provider | `KATRA_OBJECT_ENDPOINT` | `KATRA_OBJECT_REGION` | `KATRA_OBJECT_CREDENTIALS` |
| --- | --- | --- | --- |
| AWS S3 | unset | the region of the bucket, for example `eu-west-1` | `iam` for a role that the platform attaches, or `api_key` |
| Cloudflare R2 | `https://<account-id>.r2.cloudflarestorage.com` | `auto` | `api_key`, with an R2 access key ID and secret access key |

The startup stops when `KATRA_OBJECT_ENDPOINT` names a Google Cloud
Storage host (`googleapis.com`) or a Backblaze B2 host (`backblazeb2.com`).
Neither host accepts `If-None-Match` on a write. For Google Cloud Storage, set
`KATRA_OBJECT_STORE=gcs`.

`KATRA_OBJECT_ADDRESSING` sets where a request names the bucket. `virtual`
puts the bucket in the host name, `<bucket>.<host>`, and `path` puts it in the
path, `<host>/<bucket>`. AWS S3 and Cloudflare R2 support `virtual`, so keep
the default for them. With `virtual`, use a bucket name that has no dot: the
TLS certificate of AWS S3 matches only a bucket name without a dot. Set `path`
for a store that does not resolve `<bucket>.<host>`.

`KATRA_OBJECT_CREDENTIALS` declares the credential mode:

- `iam`: the service gives no key. `boto3` finds the identity in its own
  chain, and the service accepts only an identity that the platform issues:
  the role of an ECS task or an EKS pod, the role of an EC2 instance, or a
  web identity token (`AWS_WEB_IDENTITY_TOKEN_FILE` and `AWS_ROLE_ARN`). A
  static key pair in `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, a
  profile, an SSO login and a credential process each stop the startup. So
  does a key file setting.
- `api_key`: the service reads a static key pair from two files.
  `KATRA_OBJECT_ACCESS_KEY_ID_FILE` names the file that holds the access
  key ID, and `KATRA_OBJECT_SECRET_ACCESS_KEY_FILE` names the file that
  holds the secret access key. Give each file permissions that only the
  service user can read. The service refuses a file that breaks the
  [permission rule](Configuration.md#file-permissions).
  `KATRA_OBJECT_ACCESS_KEY_ID` and
  `KATRA_OBJECT_SECRET_ACCESS_KEY` stop the startup, so a key never sits in
  an environment variable.

Each request uses TLS, and the service always verifies the certificate of the
endpoint. The service ignores the endpoint that `AWS_ENDPOINT_URL` or a `boto3`
profile names, so only `KATRA_OBJECT_ENDPOINT` selects the endpoint.

Prepare the bucket before the first start:

- Give the identity of the service `s3:ListBucket` and
  `s3:GetBucketVersioning` on the bucket, and `s3:GetObject`, `s3:PutObject`
  and `s3:DeleteObject` on its objects. `HeadBucket` needs `s3:ListBucket`.
  Without it, a missing object reads as a refused access, and the read fails.
- Use a bucket that never had versioning turned on. In a bucket that keeps
  versions, a delete keeps the object as an older version, so the service
  cannot remove the content of a deleted or expired job. A suspension does
  not remove the versions written before it. Cloudflare R2 has no
  versioning.
- Block public access to the bucket. The API serves each report, and no reader
  needs the bucket.
- Turn on the server-side encryption of the bucket where the provider has a
  setting for it.

At the startup, the service sends `HeadBucket` and then
`GetBucketVersioning` to the bucket. A missing bucket, a refused credential,
an endpoint that the service cannot reach or a bucket with versioning
`Enabled` or `Suspended` stops the startup. A store that answers
`GetBucketVersioning` with `NotImplemented` keeps no versions, and passes.

#### The `gcs` object store

The `gcs` object store keeps each object in a Google Cloud Storage bucket. It
uses `google-cloud-storage`, which the `gcs` extra holds. Install both extras:

```bash
pip install 'katra[sql,gcs]'
```

When `gcs` is selected and the client is not installed, the startup stops with
a message that names the `gcs` extra.

The service writes each object with the generation precondition `0`, so a put
never replaces an object. Google Cloud Storage refuses that write with HTTP
412 when the key holds an object.

The store always uses `https://storage.googleapis.com`. So
`KATRA_OBJECT_ENDPOINT`, `KATRA_OBJECT_REGION` and
`KATRA_OBJECT_ADDRESSING` stop the startup, and the service ignores
`STORAGE_EMULATOR_HOST` and `API_ENDPOINT_OVERRIDE`. Each request uses TLS,
and the client always verifies the certificate of the endpoint.

`KATRA_OBJECT_CREDENTIALS` declares the credential mode. In each mode, the
token holds only the scope
`https://www.googleapis.com/auth/devstorage.read_write`.

- `iam`: the service gives no key, and it accepts only the identity of the
  metadata server (ADR 0105): the service account of a Cloud Run service, of a
  GKE pod with Workload Identity, or of a GCE instance. Each other identity
  stops the startup: a service account key file, a gcloud user login, an
  impersonated credential and Workload Identity Federation. So does
  `KATRA_OBJECT_SERVICE_ACCOUNT_KEY_FILE`. The message names the type of
  credential that the service found, and never the credential.
- `api_key`: the service reads a service account key from the file that
  `KATRA_OBJECT_SERVICE_ACCOUNT_KEY_FILE` names (ADR 0108). Use the JSON key
  file as Google downloads it. Give the file permissions that only the service
  user can read; the service refuses a file that breaks the
  [permission rule](Configuration.md#file-permissions). The file must be
  UTF-8 JSON of at most 16 KiB, its `type` must be `service_account`, and its
  `token_uri` must be `https://oauth2.googleapis.com/token`. Its
  `universe_domain` must be absent or `googleapis.com`. Each other kind
  of credential file stops the startup, because an `external_account` file can
  name a command that the client runs to get a token. This mode does not read
  `GOOGLE_APPLICATION_CREDENTIALS`. No message repeats the content of the file.

A key does not expire unless your organization sets an expiry, and a person who
holds the key can use each API that its service account can use. So for the
`api_key` mode:

- Create a service account for the service alone, and grant it roles on the
  bucket only.
- Set a key expiry where your organization allows one, and rotate the key.
- An organization that sets `iam.disableServiceAccountKeyCreation` blocks key
  creation. There, use the `iam` mode.

The `iam` rule has two results:

- A developer machine with a gcloud login cannot run the `iam` mode against a
  real bucket. Use the `api_key` mode there.
- `google.auth` reads `GOOGLE_APPLICATION_CREDENTIALS` before the metadata
  server. So a process that sets that variable for the Vertex vendor row
  cannot also run the `iam` mode, and the message names the variable. Unset
  it, and the Vertex row then also uses the identity of the metadata server.

Make the bucket before the first start, with each setting that the startup
check needs (ADR 0104):

```bash
gcloud storage buckets create gs://<bucket> \
  --location=<location> \
  --uniform-bucket-level-access \
  --public-access-prevention \
  --soft-delete-duration=0
```

- `--uniform-bucket-level-access` turns off the ACL of each object, so the IAM
  roles on the bucket are the only access control.
- `--public-access-prevention` sets public access prevention to `enforced`,
  so no role can make an object public. The API serves each report, and no
  reader needs the bucket.
- `--soft-delete-duration=0` turns soft delete off. A new bucket keeps each
  deleted object for 7 days, and the service then cannot remove the content
  of a deleted or expired job.
- Do not give `--retention-period` or `--enable-per-object-retention`. A
  retention policy and Object Retention Lock make a delete fail.
- Do not turn on versioning or a default event-based hold later.

Use a bucket that never had versioning turned on. When versioning goes off,
the versions written before stay in the bucket, and the startup check does not
see them.

Give the service account of the service two roles on the bucket:

```bash
gcloud storage buckets add-iam-policy-binding gs://<bucket> \
  --member=serviceAccount:<service-account-email> \
  --role=roles/storage.objectUser
gcloud storage buckets add-iam-policy-binding gs://<bucket> \
  --member=serviceAccount:<service-account-email> \
  --role=roles/storage.bucketViewer
```

`roles/storage.objectUser` lets the service read, write, list and delete the
objects. `roles/storage.bucketViewer` holds `storage.buckets.get`, which the
startup check needs. Grant no wider role.

The service uses no lifecycle rule. Do not add one: a rule that deletes an
object can remove the sources or the report of a live job, and a read of that
job then returns `500`.

At the startup, the service sends one `buckets.get` to the bucket. Each of
these stops the startup:

- The bucket does not exist.
- The request is refused with HTTP 403. The message names
  `storage.buckets.get` and `roles/storage.bucketViewer`.
- The service cannot reach the host or get a token.
- A delete can keep the content of the bucket, or the content can become
  public. The message names each field and the value it needs: versioning
  off, a soft delete duration of `0`, no retention policy, no default
  event-based hold, no Object Retention Lock, public access prevention
  `enforced` and uniform bucket-level access on. For soft delete, it gives
  the command `gcloud storage buckets update gs://<bucket> --clear-soft-delete`.

The check does not read the hold or the retention time of an object.

#### The migration step

The service never changes the schema. Run the migration as a deploy step,
before you start the service, under a user that can change the database. This
applies to SQLite too. Only the first-run app migrates a SQLite database
itself ([ADR 0110](adr/0110-the-first-run-app-migrates-a-sqlite-job-store.md)):

```bash
KATRA_DATABASE_URL=sqlite+aiosqlite:////var/lib/katra/jobs.db \
  python -m katra.migrations
```

The command reads the same database settings as the service, with the same
TLS and credential rules. On PostgreSQL, run it under a migration role: a
user that owns the tables and can change the schema. Give the service a
separate user that can only read and write the rows. Before the first
migration, let the service user use each table that the migration role
makes:

```sql
GRANT USAGE ON SCHEMA public TO katra;
ALTER DEFAULT PRIVILEGES FOR ROLE katra_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO katra;
```

Then run the step with the migration role in the URL, and its own
credentials:

```bash
KATRA_DATABASE_URL=postgresql+asyncpg://katra_migrate@db.internal:5432/katra \
KATRA_DATABASE_CREDENTIALS=password \
KATRA_DATABASE_PASSWORD_FILE=/run/secrets/katra-migrate-password \
  python -m katra.migrations
```

The command migrates the database to the latest revision. On SQLite it
creates the database file with mode `0600` where there is none. A migration changes the structure of the
tables only. It never changes a stored report, checkpoint or sources object.
The startup stops when the schema is not at the latest revision.

A schema change edits the first revision in place, so it adds no revision.
A database with another schema can be at the latest revision, and the command
does not change it. The startup compares each table and column with the ones
the service needs, and it stops on a difference, such as no
`audit_records.product_name` column. To repair the database, remove the
database that `KATRA_DATABASE_URL` names and make it again. For SQLite, delete
the file. For PostgreSQL, drop the database and create it again. You can also
point `KATRA_DATABASE_URL` at a new database. Then run the command. The new
database holds no jobs and no Audit Records. A database at a revision that this build does not
hold, such as one from a later build, takes the same repair.

#### The diagram reader step

The service reads a `diagram` Source with Mermaid's own parsers, which run in
Node (ADR 0121). The service installs nothing at its startup. Before you
start it, install Node 22.13 or newer. Then install the reader's locked packages
from the checkout, and build the reader's bundle from them:

```bash
npm ci --ignore-scripts --prefix diagram_reader
npm run build --prefix diagram_reader
```

`npm ci` installs only the versions that `package-lock.json` locks, and
`--ignore-scripts` runs no package's own install script. `npm run build`
writes `diagram_reader/dist/read.mjs`, the file that Node runs (ADR 0160). Run
the build again after a change to `read.mjs` or to the lock file. A wheel
install holds the reader's source and lock file at
`katra/_bundled/diagram_reader`, in the directory of the installed package.
Give that directory to `--prefix`, as a user that can write to it. This
command prints it:

```bash
python -c "from katra.install_paths import DEFAULT_DIAGRAM_READER_DIR as d; print(d)"
```

Without Node or the bundle, a job with a `diagram` Source fails, and the
service log names the two steps. A job with no diagram does not need the
reader.

#### The rule engine step

The service runs the rules of each framework in the rule engine, a Rust program
(ADR 0187). Before you start the service, install Rust from
[rustup](https://rustup.rs) and a C linker, `cc`. Then build the engine, as a
user that can write to the directory of the installed package:

```bash
python -m katra.build_rule_engine
```

The command installs the Rust release that `rule_engine/rust-toolchain.toml` pins
and builds the crates that `Cargo.lock` locks. Run it again after each update of
Katra. Without the engine, the service does not start, and the error names this
command.

### The startup

The service starts in this order, and a failure at a step stops the startup:

1. It reads the backend settings and builds the store. For SQLite, it checks
   the database file and its directory.
2. It reads `KATRA_RETENTION_DAYS` and `KATRA_AUDIT_RETENTION_DAYS`.
3. The `sql` store checks that the schema is at the latest revision and
   that it holds each table and column that the service needs, and no other
   column.
4. The `sql` store checks the object store: for `filesystem`, the root, and
   for `s3`, `HeadBucket` and `GetBucketVersioning` on the bucket, and for
   `gcs`, `buckets.get` on the bucket.
5. The restart scan fails each `running` job in the store, of both apps, and
   each `queued` job that names no app. Each `queued` job that `/v1`
   submitted gives up its place. The service then builds its
   Deployment from the settings rows, and it gives each free place to the
   oldest `queued` job that `/v1` submitted. Where an older job of the web
   app waits, it leaves the place to the web app for up to 15 seconds and
   one claim interval of 5 seconds, and the web app normally starts its job
   at its next claim.
   While it serves, it claims a free place every 5 seconds and at once when
   one of its jobs ends.
6. The service takes requests. The [orphan sweep](#orphan-objects) starts at
   the same time, and so does the [audit sweep](#audit-retention). Where a
   retention period is set, the [retention sweep](#retention) also starts.

The restart scan leaves a job in `awaiting-answers` and a job in a terminal
status as they are. The ASGI server runs steps 2 to 5 as the app's lifespan
startup, so do not turn the lifespan off (for example with
`uvicorn --lifespan off`). The scan is correct for a single instance only.
With two instances on one shared store, the scan at the start of one instance
fails the jobs that the other instance still runs.

A store call that starts or ends a run has 60 seconds. Where the store refuses
the write that ends a run, or does not answer in time, the service fails the
job. The job keeps the charge that the run measured, and the service does not
run it again. Where the store refuses that write too, the job stays `queued`
or `running`, the log names the job, and the next start fails it.

### Retention

`KATRA_RETENTION_DAYS` sets the retention period of a job, in days. The
period starts at the last update of the job. When the setting is unset, the
service keeps every job for ever. The value must be a whole number from 1 to
36500. Any other value stops the startup, and an empty value also stops it.

When the period is set, a sweep in the service deletes each expired job. The
sweep runs when the service starts and then once each hour, so a job stays
for one hour after its period at most. The sweep deletes a job that has
ended: a job in a terminal status (`completed`, `failed`, `rejected` or
`awaiting-answers`), or an [unreadable job](#a-job-from-an-older-schema-version).
It never deletes a `queued` or `running` job, or a job whose follow-up or
amendment job is `queued` or `running` (ADR 0107). The store checks the period again when it
deletes the job, so a job that changes after the sweep finds it stays. A swept job is deleted the same way as a
job that its owner [deletes](#deleting-a-job): the job keeps its usage row,
and the service log gets one line with the cause `retention`. The service
uses no bucket lifecycle rule (ADR 0066).

The sweep works on the `memory` store and on the `sql` store. Each instance
of the service runs its own sweep. Two sweeps on one shared store do not
delete a job twice, because the second delete finds no job.

### Audit retention

`KATRA_AUDIT_RETENTION_DAYS` sets how long an Audit Record stays, in days.
The default is 365. The value must be a whole number from 1 to 36500, and any
other value stops the startup. No other setting, no job retention and no
account delete removes an Audit Record (ADR 0145).

The audit sweep runs after the retention sweep, at the same times. Each pass
first checks the full chain of the Audit Records. The check reads the
records in short reads that hold no lock, so a write does not wait for it.
Where the reads find a break, the check reads the chain again under the
lock of the chain head, so a sweep that ran during the reads causes no false
break.

A new break, or a break that moved to another record, writes an error line
to the service log and an `audit_chain_broken` Audit Record. A break that
stays at the same record writes neither again. Each administration page of
the web app shows a banner while a break is set. The check of the sweep only
sets a break. Only a check that an administrator starts on the Audit page
clears it, when that check finds no break. The service keeps running.

Then the pass finds the newest Audit Record that is older than the period.
It deletes that record and each record with a lower number, and writes an
`audit_swept` Audit Record that holds the number of deleted records and the
hash of the last deleted record. The next chain check starts from that
record. A failed pass writes the error to the log, and the next pass runs.

### Orphan objects

An orphan is an object that no job row names. A row names the sources of its
job, and it names the report only after the service wrote the digest of the
report. A usage row names no object. An orphan stays when the object store
does not delete an object after a delete or after a refused submission. An
orphan also stays when the service stops between the write of an object and
the write of its row.

The orphan sweep deletes each orphan that is older than one day. The day is
much longer than the time between the write of an object and the write of its
row. The sweep never deletes an object that a row names, or an object of a
job that is queued or running: a later save of that job can still name it. It
also never deletes a key that the service does not write, for example a file that an
operator puts under the object root. The `filesystem` store enters no
symbolic link when it lists the root.

The orphan sweep runs on every start-up, also when `KATRA_RETENTION_DAYS`
is unset. It runs after the retention sweep, at the same times. Each pass
writes one line to the service log with the number of objects that it
removed. A failed pass writes the error to the log, and the next pass runs.
The `memory` store keeps its objects under its temporary root, so its sweep
works there as on the `sql` store.

### Adding a new backend

Each backend value is a row of a table, and no code branches on a backend
name. `JOB_STORES` in [`src/katra/store_backends.py`](../src/katra/store_backends.py)
holds the job stores, `OBJECT_STORES` in
[`src/katra/objects.py`](../src/katra/objects.py) holds
the object stores, and `DATABASES` in
[`src/katra/sql_store.py`](../src/katra/sql_store.py)
holds the databases of the `sql` store, keyed by the driver of the URL.
`DATABASE_CREDENTIALS` and `DATABASE_IAM` in the same file hold the values of
`KATRA_DATABASE_CREDENTIALS` and `KATRA_DATABASE_IAM`. A row
field has no default, so a new row states every fact.
[`tests/test_backends.py`](../tests/test_backends.py) checks each table against
the `Literal` that names its values. It also checks that the contract suite in
[`tests/test_job_store.py`](../tests/test_job_store.py) runs on every backend
pair, so a new row runs every contract test. A new job store implements the
`JobStore` protocol. These are some of the protocol's methods:

| Method | What a backend must do |
| --- | --- |
| `reserve` | **Counts and inserts in one atomic operation.** Every bound admission enforces — the concurrency ceiling, the per-owner rate, the per-owner token budget and the deployment's global token budget — is enforced here and nowhere else. A backend that checks and then inserts has put the race back: two submissions that each read the count before either inserts both pass a ceiling of one. The record's owner is an **Account** that exists before its first job, and the operation makes no owner. The account's Limit Override replaces the install value of each limit that it names. A job that passes every bound while each place of the install limit is held is stored as `queued` with no place (ADR 0142). A waiting job holds no place. The admission adds the `queued` jobs of both apps that wait to the count of held places, so a new job waits while a job of either app waits. |
| `principal` | The principal of an issuer and a `sub`, or nothing. It creates nothing. |
| `startup_check` | Raises where the store cannot serve. The `sql` store checks its schema revision, its tables and columns, and then its object store. The app calls it before the restart scan. |
| `get` | The whole record, for the driver that runs the job. |
| `owned` | The record an owner ID owns, as an envelope: without the sources, the report, the checkpoint and the resumption. For a job of another schema version, it also leaves out the answers, the fact keys, the framework selection and the node runs. These are the parts the schema version covers, so it reads a job of any version. Where a stored part of the envelope does not parse, it returns an `UnreadableRecord`, so one row never stops a list. It reads a stored facet answer with the value the service wrote when it admitted the answer. Ownership is checked before anything is copied, so a foreign job costs what a missing one costs. |
| `sources` | The owned job's sources. A route reads them after it checks that the job is readable. Raises `UnreadableSchema` where they do not parse. |
| `report_json` | The owned job's report, already serialised. |
| `events_after` | A job's status and the events past a cursor, and nothing else. |
| `save` | The record back, for a job that already exists. A save whose status change is no edge of the job lifecycle raises `StatusMoved`, so a job that a later start failed stays failed. On `sql`, a save also raises `StatusMoved` where another writer changed the status after the save read it, and where the stored status is not a status that the service lists. |
| `queued` | The ID and the owner ID of each `queued` job, oldest first. The web app reads it to fail the queued jobs of a disabled account. |
| `claim` | Gives a free place in the install limit to the oldest waiting `queued` job of both apps when the claiming app submitted it, and returns its ID and owner ID, or nothing. Where the oldest waiting job is of the other app, the claim gives `Yielded` with its ID, starts nothing and leaves the place free, and the other app starts that job at its next claim. The claim takes `pass_over`: where the oldest waiting job is that job, the claim starts the oldest job of the claiming app instead. Each app leaves the free places to a job of the other app for up to 15 seconds and one claim interval of 5 seconds, then passes over that job for 15 seconds, then leaves the places to it again (`ClaimYield`, in process memory). While the other app does not run, the wait and the pass-over repeat, so with short jobs a place can be empty for about half of the time. The cost continues until the job of the stopped app starts, fails or leaves the queue: start that app, or disable the account of the job. A claim that does not leave the place to the job, outside a pass-over, ends the wait, so the job gets a full wait when it waits again. The places are for the whole install, and each app claims only the jobs that it submitted. It locks the `install` row, then the admission lock, and it skips each job of a disabled account. Each app starts the claimed job through `JobAnswers.claim`. |
| `give_back` | Takes back the place of one job that is still `queued`, under the admission lock. `JobAnswers.claim` calls it when the start of the claimed job raises, so the next claim gives the place again. Where the give-back fails too, the job keeps its place until a restart, and the log names the job. |
| `fail_queued` | Fails one `queued` job with a given failure kind, `never_started` or `account_disabled`, and its message, and returns whether it failed. It fails a job of any schema version, and it leaves an unreadable job as stored and logs it. A job that another writer moves after the read stays as that writer stored it, and the call returns false. |
| `expired` | The ID and the owner ID of each job that has ended, in a terminal status or unreadable, whose last update is before a given time. The retention sweep deletes each one through `delete`. |
| `sweep_orphans` | Deletes each object written before a given time that no job row names, except an object of a queued or running job, and returns the number of objects it removed. The orphan sweep calls it. |
| `fail_running` | Fails each `running` job of both apps as `service_restarted`, and each `queued` job that names no app as `never_started`, each with its message, and returns their IDs. Each other `queued` job stays queued, and a `queued` job of the app that starts gives up its place (ADR 0154). The scan assumes that one instance serves the store (ADR 0154), so it also fails the running jobs of the other app. It settles each job through `JobRecord.transition`, so the job keeps its full charge and gets a status event. It leaves an unreadable job as stored and logs it. A job that another writer moves after the read stays as that writer stored it, and the call does not return its ID. |

Each read returns a record's `schema_version` as the record stored it, and no
method changes it. The routes read it to [refuse a job from an older schema
version](#a-job-from-an-older-schema-version).

The three read methods are separate because a read that copies a whole report to
answer a question about its status is the expensive path, and no bound applies to
reads at all.

## Logs

Each log line of the service is one JSON object with six fields, in this
order: `time` (RFC 3339, UTC), `severity`, `service`, `message`, `logger` and
`request_id`. Cloud Logging and Splunk read these fields with no setup. The
`message` of an error line holds its traceback. JSON escapes each line break,
so each record stays on one line.

The `service` field holds the display name of the deployment, the setting
`KATRA_BRAND_NAME`, or `Katra` where no name is set. No log message holds the
product name as fixed text: `test_no_page_text_spells_the_product_name`
refuses it in each string of the service's code, other than a docstring and
each exception that the lint lists. A save of a new name changes the field of
the next line, with no restart. A line that the service writes before it reads
the settings holds `Katra`, and so do the first two lines of `uvicorn`,
"Started server process" and "Waiting for application startup.". Each later
line of `uvicorn`, also a stop line, holds the display name of the one app that
the process serves. Where one process serves two apps, each app names its own
lines, and a start or a stop line of `uvicorn` can hold `Katra`. The `logger` field holds the Python module that
wrote the line, for example `katra.api`, whatever the name is.

An Audit Record's line is an OCSF event, not a line of these six fields. Each
record stores the display name in force at its write, in the column
`product_name` of `audit_records`, and the chain hash covers it. Its line
holds that name in `metadata.product.name` and `metadata.product.vendor_name`,
and in each name of the service (`service.name`, `actor.app_name`,
`src_endpoint.svc_name`). So a save of a new name changes these fields on
each new audit line. Change each rule of a log system that filters on
`metadata.product.name` at the same time as the name. The Audit page export
encodes each record from the name that it stores. So the line in the log
system and the export name the same product, also after a rename.

A change of the display name in force writes a `brand_changed` Audit Record,
with `detail` `{"old": ..., "new": ...}`, and the record stores the new
name. A save of the Settings page writes it in the transaction of the save,
before `settings_changed`, with the administrator as the actor. At each start,
the service compares the name in force, which `KATRA_BRAND_NAME` in the
process environment can set, with the name of the newest record. Where the two
differ, it writes the record once, with the service as the actor. A store with
no record writes none.

Each request gets a new `request_id`, and each line that the request writes
carries it. The service makes the ID and does not read one from the request.
Each line of a job carries the ID of the request that started the job. Where
the web app continues a job at its pause, the **Resumed Job** carries the ID of
the request that started the paused job. Each other line has the `request_id`
`null`, for example a line of the start or the stop of the service, a line of a
sweep, or a line that `uvicorn` writes before the app gets a request.

The service writes its log lines through the Python `logging` module, under
the logger `katra`. The app does not configure logging, so the
server must do it. Without a log configuration, Python drops each `INFO` line
of the service, and `uvicorn` writes its own lines as plain text. The `INFO`
lines include the line of each [delete](#deleting-a-job) and the line of each
pass of the [orphan sweep](#orphan-objects).

A configuration file cannot send Python warnings to the log, so Python
writes each warning to stderr as plain text.

Give `uvicorn` this log configuration, for example as
`/etc/katra/logging.json`. It is `katra.log_lines.LOG_CONFIG`, which the web
app applies too:

```json
{
  "version": 1,
  "disable_existing_loggers": false,
  "formatters": {"json": {"()": "katra.log_lines.JsonLines"}},
  "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "json"}},
  "root": {"level": "WARNING", "handlers": ["stderr"]},
  "loggers": {
    "katra": {"level": "INFO"},
    "webapp": {"level": "INFO"},
    "uvicorn": {"level": "INFO"},
    "google.auth._default": {"level": "ERROR"}
  }
}
```

The configuration writes only the errors of `google.auth._default`. That
logger warns when a Google login carries no project. The service reads the
Vertex project from `KATRA_VERTEX_PROJECT` and never from the login, so the
warning is not a fault.

```bash
uvicorn --factory katra:create_app --log-config /etc/katra/logging.json --no-proxy-headers
```
