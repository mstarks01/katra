# Troubleshooting

This page lists symptoms of a failed model call or a slow run. For each
symptom, it gives the cause and the next step. Start with the job page, then
read the server log.

## What the job page shows

A failed job shows one line on its page. The line says what failed, where it
failed and what to do next. It names the step, the vendor, the model and,
for a network failure, the endpoint host. It holds no text of the provider
and no traceback. The `/v1` poll response holds the same facts in its
`failure` field (see [HTTP API](HTTP-API.md#lifecycle)).

| Kind | What it means |
|---|---|
| `network` | The server could not open a connection to the endpoint host. |
| `timeout` | The vendor did not answer in the time limit of one call. |
| `invalid_request` | The vendor refused the request. |
| `authentication` | The vendor refused the credential. |
| `quota_exhausted` | A quota or a spend limit at the vendor is used up. |
| `throttled` | The vendor limited the rate of requests. |
| `unavailable` | The vendor had a server error. |
| `unknown` | The call failed for a reason that the service does not classify. |
| `deadline` | The run took longer than the job deadline. |

A job that failed for another reason shows a general line. The server log
then holds the cause.

## Read the log lines

The server writes each log line as one JSON object. Use `jq` to show each
line as one line of text:

```sh
jq -rR '(fromjson? | "\(.time) \(.severity) \(.logger // "audit"): \(.message)") // .'
```

The command keeps each line that is not JSON as it is. Send the server output
into it, for example `uv run python webapp/main.py 2>&1 | jq -rR '...'`.

A failed model call writes a `katra.retry` line. The line names the node, the
binding, the vendor, the model, the endpoint host, the kind and the exception
type. For example:

```text
node extract on tiers.base, vendor vertex, model gemini-3.5-flash-lite, host aiplatform.googleapis.com: the model call failed at attempt 3/3 (network: APIConnectionError); attempts_spent
```

The line holds no text of the provider, because that text can quote the
prompt.

## A Vertex AI call fails with a bare 400 error

**Symptom.** A call to a Gemini model fails with `invalid_request:
BadRequestError`. Vertex AI gives only "Request contains an invalid
argument." and names no field.

**Cause.** Google documents that a complex response schema fails with this
error. The service removes the `pattern`, `default` and `title` keywords from
the schema of each node for a Gemini model on the `vertex`, `gemini` and
`openrouter` rows. The validation of each node still applies each pattern and
each default when the answer arrives.

**Next step.** Read the `katra.retry` line for the node and the model. Check
that the model name is correct and that the location serves the model. Use the
`global` location. If the error stays, choose another model for the tier on the
Settings page.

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
