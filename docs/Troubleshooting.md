# Troubleshooting

This page lists symptoms of a failed model call, a failed model answer, a
failed review or a slow run. For each symptom, it gives the cause and the next step. Start with the job page, then
read the server log.

## What the job page shows

A failed job shows one line on its page. The line says what failed, where it
failed and what to do next. It names the step, the vendor, the model and,
for a network failure, the endpoint host. For `model_not_served`, it names the
saved location or region where the vendor row has one. It holds no text of the provider
and no traceback. The `/v1` poll response holds the same facts in its
`failure` field (see [HTTP API](HTTP-API.md#lifecycle)).

| Kind | What it means |
|---|---|
| `network` | The server could not open a connection to the endpoint host. |
| `timeout` | The vendor did not answer in the time limit of one call. |
| `invalid_request` | The vendor refused the request. |
| `input_too_large` | The vendor refused the request, because the input is too large for the model. |
| `model_not_served` | The vendor answered `404`: it does not serve the model at the saved location, or with the saved settings. |
| `authentication` | The vendor refused the credential. |
| `quota_exhausted` | A quota or a spend limit at the vendor is used up. |
| `throttled` | The vendor limited the rate of requests. |
| `unavailable` | The vendor had a server error. |
| `unknown` | The call failed for a reason that the service does not classify. |
| `truncated` | The vendor stopped the answer of a node at the output limit of its tier. |
| `content_filter` | The vendor stopped the answer of a node at its content filter. |
| `empty_answer` | A node got an answer with no text and a normal stop, so it wrote nothing. |
| `invalid_answer` | The answer of a node did not fit its schema, also after its one re-ask. |
| `unmatched_rows` | The rows of the diagram batches of `extract` did not answer each part of the diagrams once, or did not give a model of them. |
| `deadline` | The run took longer than the job deadline. |
| `critic_unreconciled` | The critic of a framework did not rule on each draft, also after its one re-ask. |
| `critic_batch_limit` | A framework drafted more findings than its critic reviews in one job. |
| `join_roster_limit` | The sections of a long text named more elements than one join call reads. |
| `join_flow_limit` | The sections of a long text named more data flows than one join call reads. |
| `join_input_limit` | The input of the join call is above the input limit of the model of `extract`. |
| `section_answer_invalid` | The answer of one section of `extract` gave no model, also after its re-ask. |
| `section_answers_invalid` | More section answers of `extract` failed than the re-asks of one job, the section answers merged into no model, or the merge named another count of units than the calls of `assert`. |
| `join_answer_invalid` | The answer of the join call of `extract` gave no model. |
| `service_restarted` | The service stopped while the job ran. Submit the job again. |
| `never_started` | The service cannot run the queued job: another schema version wrote it, its record does not read, its Owner can no longer run one of its frameworks, or the Deployment cannot build its runner. The server log names the reason. |
| `account_disabled` | An administrator disabled the account of the queued job. |

A job that failed for another reason shows a general line. The server log
then holds the cause.

## The review of a framework did not rule on each finding

**Symptom.** The job page says that the service asked the review of a
framework two times and that the review did not rule on each finding. The
`/v1` poll response shows the kind `critic_unreconciled`.

**Cause.** The critic of the framework left out a draft, ruled on a draft two
times, or gave a verdict that breaks a rule of the review. The re-ask of the
critic did not repair it. The line names no draft, because the model writes
the draft IDs. The server log names each problem.

**Next step.** Submit the analysis again. The critic is a model, so a second
run can reconcile. If each run fails the same way, choose another model for
the critic on the Settings page.

## A framework found more findings than its review takes

**Symptom.** The job page says that the analysis of a framework found more
findings than the service reviews in one analysis. The `/v1` poll response
shows the kind `critic_batch_limit`, the framework, the critic node and the
count of findings.

**Cause.** The critic of a framework rules on its drafts in batches, and one
job gets at most `MAX_CRITIC_BATCHES` batches for each framework. The token
reservation of the job counts that many critic calls, so the service stops the
job before the critic runs. The stop costs no critic call.

**Next step.** Split the system into smaller parts, and submit each part as
its own job.

## The sections of a long text named too many elements

**Symptom.** The job page says that the sections of the description name more
parts than the service joins in one analysis. The `/v1` poll response shows
the kind `join_roster_limit`.

**Cause.** The service cuts a long text into sections, one `extract` call
reads each section, and one join call reads the merged elements. The join
reads at most `MAX_ROSTER_ROWS` (300) elements and stubs
(`join_roster_limit`), and at most `MAX_FLOW_ROWS` (300) distinct data flows
and stubs (`join_flow_limit`), so the service stops the job before the join.
Where the join input is above the input limit of the model of `extract`, the
kind is `join_input_limit`: ask the administrator to choose a model with a
larger input limit for that tier on the Settings page
([ADR 0174](adr/0174-a-large-text-job-is-extracted-in-sections-and-merged-by-code.md)).

**Next step.** Split the system into smaller parts, and submit each part as
its own job.

## The answer of a model node ended the run

**Symptom.** The job page says that the vendor stopped the answer, sent an
empty answer or sent an answer in the wrong form. The line names the step,
the vendor and the model. The `/v1` poll response shows the kind
`truncated`, `content_filter`, `empty_answer`, `invalid_answer` or
`unmatched_rows`, and the `place` names the graph `node`.

**Cause.** The call itself did not fail, but its answer cannot go to the
next step:

- `truncated`: the answer used all of the output limit of the tier. The
  reasoning tokens of the model count against the same limit.
- `content_filter`: the content filter of the vendor stopped the answer. The
  same request stops the same way again.
- `empty_answer`: the answer had no text, and the vendor reported a normal
  stop. A stop at the output limit or at the content filter shows its own
  kind. The service reads a stop that litellm does not know, such as
  `model_context_window_exceeded` or `pause_turn`, as a normal stop.
- `invalid_answer`: the answer did not fit the schema of the node. The
  service asked the model again one time with the errors, and the second
  answer did not fit either.
- `unmatched_rows`: the rows of the diagram batches of `extract` did not
  answer each part of the diagrams once, or did not give a model of them.

The line holds no text of the answer. The server log names the node, the
model and, for `invalid_answer`, the fields that failed.

**Next step.** For `truncated`, set a higher output limit for the tier in
**Advanced sampling** on the Settings page, up to the output ceiling of the
model, or choose a model with a higher ceiling. For `content_filter`, choose
another model for the tier. For `empty_answer`, `invalid_answer` and
`unmatched_rows`, submit
the analysis again. If each run fails in the same way, choose another model
for the tier.

## Test connection works and warns about a low output ceiling

**Symptom.** "Test connection" on the Settings page says that the connection
works. Below that, a warning says that a model writes at most a number of output
tokens, below the target of a tier or an override, and that a large
description can stop with `truncated` on this model.

**Cause.** The config states no `max_output_tokens` for that tier or
override, so its cap is the output ceiling of its model, which is below the
target (see [Configuration](Configuration.md#sampling)). A small description
runs. A description with many elements can need more output than the ceiling
allows.

**Next step.** To analyze a large description, choose a model with a higher
output limit for the tier or the override. To keep the model, do nothing: the
warning stays while the ceiling is below the target. A cap that you set in
**Advanced sampling** stops the warning, but it cannot go above the ceiling.

## The log warns that an answer used most of the output limit

**Symptom.** The server log shows a `WARNING` line on the `katra.retry`
logger after an attempt answered:

```text
node critic_stride on tiers.strong, vendor vertex, model gemini-3.8-flash, host aiplatform.googleapis.com, location global: the answer used 50000 of max_output_tokens 65536 (share 0.76, warning share 0.75); the output count holds any thinking tokens
```

**Cause.** The answer of the node used the warning share of the output limit
of its tier, or more. The line gives the share of the answer and the warning
share. The call finished, and the job continues. A larger input, such as a
system with more elements or more drafts, can stop the same node at the
limit. Then the job fails with `truncated`. The count is the output count
that the vendor reports, and it holds the thinking tokens of the model. Each
vendor counts the thinking tokens against the same limit. The line holds no
text of the answer.

**Next step.** Raise the output limit of the tier in **Advanced sampling** on
the Settings page, if the published ceiling of the model is higher than the
limit. If the limit is already at the ceiling of the model, choose a model
with a higher ceiling. Issue #2804 names the nodes whose output grows with
the size of the system.

## Read the log lines

The server writes each log line as one JSON object. Use `jq` to show each
line as one line of text:

```sh
jq -rR '(fromjson? | "\(.time) \(.severity) \(.logger // "audit"): \(.message)") // .'
```

The command keeps each line that is not JSON as it is. Send the server output
into it, for example `uv run python webapp/main.py 2>&1 | jq -rR '...'`.

The Google warning "No project ID could be determined" is not a fault: the
service reads the Vertex project from its own setting, never from the Google
login. The log configuration of the service does not write that warning.

Each model call writes one `katra.retry` line for each attempt. The line names
the node, the binding, the vendor, the model, the endpoint host and, where the
vendor row has one, the saved location. Then it
gives the attempt number and the times of the attempt.

An attempt that answers writes an `INFO` line with the token counts of the
answer:

```text
node extract on tiers.base, vendor vertex, model gemini-3.5-flash-lite, host aiplatform.googleapis.com, location global: attempt 1/3 answered (first byte in 2.41 s, total 2.58 s); tokens: input 1200, output 340, thinking 120
```

An attempt that answers close to its output limit also writes a `WARNING`
line. See
[The log warns that an answer used most of the output limit](#the-log-warns-that-an-answer-used-most-of-the-output-limit).

A failed attempt writes a `WARNING` line when the loop tries again, and an
`ERROR` line when it stops. The line names the kind, the exception type and
the times that the attempt reached:

```text
node extract on tiers.base, vendor vertex, model gemini-3.5-flash-lite, host aiplatform.googleapis.com, location global: the model call failed at attempt 3/3 (timeout: Timeout; no first byte after 300.01 s, total 300.01 s); attempts_spent
```

Each time counts from the start of the attempt:

| Text | What it means |
|---|---|
| `connected in` | The connect phase ended: the name lookup and the TCP and TLS handshake. |
| `first byte in` | The response headers arrived. The rest of the time is the read of the answer. |
| `total` | The attempt ended, with an answer or with a failure. |
| `no connection after` | The connect phase did not end before the attempt failed. |
| `no first byte after` | No response headers arrived before the attempt failed. |

The line leaves out a phase that the transport does not report:

- The connect phase shows only on the `httpx` transport of litellm. The default
  transport of litellm, aiohttp, does not report it.
- The first byte does not show on the `openai` and `bedrock` rows. The service
  gives those calls no client of its own, so litellm uses the client that it
  keeps. That client has no timing hook.

A long time to the first byte with a short read means that the vendor was slow
to start the answer. Compare the token counts with the time: a large output
count explains a long read.

The output count holds the thinking count. The thinking count shows only where
the vendor reports it.

The line holds no text of the prompt, of the answer or of the provider's
message, because that text can quote the prompt.

## A Vertex AI call fails with a bare 400 error

**Symptom.** A call to a Gemini model fails with `invalid_request:
BadRequestError`. Vertex AI gives only "Request contains an invalid
argument." and names no field.

**Cause.** Google documents that a complex response schema fails with this
error. The service removes the `pattern`, `default` and `title` keywords from
the schema of each node for a Gemini model on the `vertex`, `gemini` and
`openrouter` rows. It also removes `maxItems` from each array whose items are
an `enum`, because Vertex AI refuses that pair. Each other `maxItems` stays.
It removes an `enum` of more than 100 values, because Vertex AI refuses a large
`enum`. So the capability key of the `capabilities` node goes as a plain string.
The validation of each node still applies each pattern, each default and each
length bound when the answer arrives. A capability key that is not in the
capability table gets one re-ask. If the last answer still holds that key, the
service drops the row and logs `dropped capability row <n>: its key is not in
the capability table`, where `<n>` is the index of the row.

**Next step.** Read the `katra.retry` line for the node and the model. Check
that the model name is correct and that the location serves the model. Use the
`global` location. If the error stays, choose another model for the tier on the
Settings page.

## A call fails with `input_too_large`

**Symptom.** A job fails with the kind `input_too_large`. The job page says
that the analysis is too large for the model.

**Cause.** The vendor refused the input of one model call. The service gives
the failure this kind in each of these cases:

- LiteLLM reads the answer of the vendor as an input over the context window
  of the model, the answer holds the code `context_length_exceeded`, or the
  call fails with the status `413`. LiteLLM gives a `413` of Anthropic the
  status `400`, so the next case holds it.
- The vendor refused the request for another reason than its schema, and the
  request counts as more tokens than the input limit of the model. The count
  is one token for each 2 bytes of text, which is mostly too high. So a very
  large request that the vendor refuses for another cause can get this kind.

The service sends the request before it knows that the input is too large. So
the job fails after its earlier calls used tokens. The service does not try
the call again, because the same request gets the same answer.

**Next step.** Split the system into smaller parts, and submit each part as
its own job. Or choose a model with a larger input limit for the tier on the
Settings page.

## A call fails with `model_not_served`

**Symptom.** A job fails with the kind `model_not_served`. The job page says
that the vendor does not serve the model. On the `vertex` and `bedrock` rows,
the line also names the saved location or region.

**Cause.** The vendor answered `404` to the model call. The vendor does not
serve the model at the saved location or region, the model is retired, or
the model name is wrong. A `404` for another cause, such as a wrong project,
gets the same kind, because the service reads the text of a `404` only to find
a schema refusal.
The service does not try the call again, because the same request gets the
same answer. OpenRouter's `404` "no endpoints found" gives `invalid_request`,
because it can refuse how the schema was sent. It gives `model_not_served`
where its text names the data policy of your OpenRouter account or a model with
no provider.

**Next step.** On the Settings page, check the model of the tier and the saved
location, region or project of the vendor. Then click "Test connection". The
test asks the vendor for each selected model, and it names a model that the
vendor does not serve. A Claude model on Vertex AI gets no model request (see
[Web App](Web-App.md)). On Vertex AI, choose a location that the
documentation of the model lists. On OpenRouter, also check that the data
policy of your account allows a provider of the model.

## A call fails after the full time limit

**Symptom.** A call fails with `timeout: Timeout` after the time limit of one
call, and the next attempt fails the same way.

**Cause.** Two limits bound a run:

- The time limit of one call, `timeout_ms` in `config/resilience.toml`, bounds
  one HTTP request. The default is 300 seconds. The retry loop makes up to
  `attempts` requests for each node, so one node can wait three times that.
- The job deadline, `job_deadline_ms`, bounds the whole run. The default is 900
  seconds. When the deadline stops a run, the job fails with the kind
  `deadline`, and the log names the nodes that ended before it.

A `timeout` means that the connection opened and the vendor did not answer in
time. A connection that does not open fails earlier, as `network` (see the next
section).

**Next step.** Try again later. If each run fails the same way, raise
`timeout_ms` or lower the size of the request. Use the job deadline to stop a
run that waits too long in total.

## A call fails at once with `network`

**Symptom.** A call fails in about 10 seconds or less with the kind `network`.
The job page says that the server could not connect to a host.

**Cause.** The connect phase of one call has its own limit of 10 seconds,
apart from the time limit of the answer. The connect phase is the name lookup
and the TCP and TLS handshake with the endpoint or with the proxy. A server
with no route to the vendor, a host name that does not resolve, a refused
connection, a proxy that refuses the tunnel, a certificate that does not
verify, or a connect phase that does not end in 10 seconds gives a `network`
failure. The retry loop tries again, so a run with three attempts fails in
about 30 seconds.

The limit does not reach the token fetch of a Vertex AI call. That fetch goes
through `google.auth`, which opens its own connection.

**Next step.** Check the network of the server, its DNS, and its proxy
settings. From the server, open a connection to the host that the line names,
for example `curl -sS -o /dev/null -w '%{http_code}\n' https://aiplatform.googleapis.com/`.

## The log shows `[Errno 101] Network is unreachable`

**Symptom.** A litellm line shows `[Errno 101] Network is unreachable`, often
with the host `oauth2.googleapis.com`. The `katra.retry` line shows
`network: APIConnectionError`.

**Cause.** The server has no route to the network. On a Vertex AI call, the
token fetch fails first, because it is the first connection of the call.

**Next step.** Repair the network route of the server. Check the default route,
the VPN and the proxy settings. Then run the analysis again.

## A Vertex AI call waits about 46 seconds before it starts

**Symptom.** The log shows a `google.auth` warning about credentials
"without a quota project". The first call of a run then waits about 46
seconds.

**Cause.** The Application Default Credentials file holds no quota project, and
the process environment names no project. `google.auth` then asks the metadata
server of Google Compute Engine for the project. A workstation has no such
server, so the probe waits until it fails.

**Next step.** Set the quota project of the credentials file:

```sh
gcloud auth application-default set-quota-project your-gcp-project
```

Or set `GOOGLE_CLOUD_PROJECT=your-gcp-project` in the environment of the
server.

## See the debug lines of litellm

**Symptom.** You need the requests that litellm sends, and `LITELLM_LOG=DEBUG`
shows nothing.

**Cause.** The service removes the handler that litellm adds to its loggers, so
that each litellm line goes to the JSON handler of the service.
`LITELLM_LOG` sets the level of that removed handler, so it has no effect.

**Next step.** Start the web app with the level of the `LiteLLM` logger set to
`DEBUG`:

```sh
uv run python -c "import logging, runpy; logging.getLogger('LiteLLM').setLevel(logging.DEBUG); runpy.run_module('webapp.main', run_name='__main__')"
```

**Warning.** The debug lines hold the full prompts and the answers. The prompts
hold the text that a person submitted. The lines also name the project and the
endpoint URLs. They go to the same log stream as each other line, so a log
shipper also gets them. Use this only on a server that you control, send the
output to a local file and not to a shipped log, and stop the wrapper when you
are done. Then delete the file.
