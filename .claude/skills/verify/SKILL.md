---
name: verify
description: Launch and drive the katra /v1 job API locally to verify changes at the HTTP surface.
---

# Verifying Katra

The runtime surface is the FastAPI app from `katra.api.create_app()`.
`/v1` serves only a Machine Account. A Machine Account presents an **API Key**
or an OIDC token in `Authorization: Bearer`. The launch below makes a Machine
Account for each `sub` of `tests.factories.TOKENS`, issues one API Key through
the store's one issuer, and prints the key once.

## Launch offline

`OidcSettings` refuses a JWKS URL that is not `https://`, so a local JWKS
server on `http://` cannot stand in for an IdP. Pass a verifier to
`create_app()` in its place. `tests.factories.memory_store` gives a `memory`
store with a Machine Account, a source row and a Principal for each `sub` it
names. A runner in place of a **Deployment** also needs each setting the
Deployment would give. Take them from `tests/test_api.py`, as `make_client`
does:

```python
import os
import sys

os.environ |= {"KATRA_OFFLINE": "1", "KATRA_JOB_STORE": "memory"}
sys.path.insert(0, os.getcwd())  # run from the repository root

import asyncio

import uvicorn
from katra.account_model import Actor
from katra.api import create_app
from tests import test_api
from tests.factories import SEEDING_BUDGET, TOKENS, StubPipelineRunner, memory_store

store = memory_store(*TOKENS.values())
issued, _ = asyncio.run(store.account_tables.machine_accounts.issue_api_key("alice", days=90, actor=Actor()))
print("API Key of alice:", issued.key)

app = create_app(
    store=store,
    runner=StubPipelineRunner(),
    carried_frameworks=("stride",),
    carries_catalog=False,
    limits=test_api.TEST_LIMITS,
    job_deadline_seconds=test_api.TEST_DEADLINE_SECONDS,
    wave_allowance_seconds=0.0,
    max_active_jobs=test_api.TEST_MAX_ACTIVE_JOBS,
    budget=SEEDING_BUDGET,
    install_running_jobs=10,
    verifier=test_api.FakeVerifier(),
)
uvicorn.run(app, port=8470)
```

- Send the printed key as `Authorization: Bearer <key>`. The OIDC path takes
  `test_api.auth("alice-token")`; `bob-token`, `carol-token` and `dave-token`
  are the other Machine Accounts in `tests.factories.TOKENS`.
- Set the env vars **before** you import `katra.api`.
- `KATRA_JOB_STORE` has no default. For the `sql` store on SQLite, build the
  store from `tests.sql_stores.sql_env(<new directory>)` and pass it through
  `tests.factories.with_machines(store, *TOKENS.values())`.
- uvicorn is a `web` dependency-group member, not a wheel dependency. The
  group is in `[tool.uv] default-groups`, so `uv sync` installs it.

`create_app()` with no runner uses the real ADK graph: the **Deployment**
builds an `katra.pipeline.AdkPipelineRunner` for each framework
selection (`katra.deployment.Deployment.runner`). A submitted job
then calls the vendor that each model tier names, and it fails without a tier
config and credentials. To run the real graph on canned model output, build a
pipeline with a `resolve_model` that returns a `BaseLlm` stand-in, as
`tests/test_pipeline.py` does.

## Flows worth driving

- `GET /healthz` unauthenticated → 200.
- `POST /v1/jobs` (Bearer API Key, `{"sources": [{"kind": "description", "label": ..., "text": ...}],
  "frameworks": [{"name": "stride"}]}`) → 201 + Location; with the stub runner
  the job completes in the background almost instantly.
- `GET /v1/jobs/{id}` → completed + per-node progress; never contains the report.
- `GET /v1/jobs/{id}/report` → full report JSON; `/events` → SSE stream that
  replays and closes on terminal jobs (`curl -N`, `Last-Event-ID` resumes).
- Ownership: a second Machine Account's token must get 404 (not 403) on all
  reads.
- API Keys: an unknown key (`katra_api_` and 52 `a`) gets the same 401 as a
  revoked one; an expired key gets 401 with `key-expired`;
  `"questions": true`, any `answers_from` or a non-empty `links` gets 422.
- A valid token with no Machine Account (`IssuerVerifier` in
  `tests/test_api.py`) → 403 with "ask an administrator".
- Errors: no/expired/tampered token → 401 problem+json with
  `WWW-Authenticate: Bearer`; sources over `max_source_bytes` or `max_sources`
  (`test_api.TEST_LIMITS` in the offline launch: 512 bytes, 3 sources) → 413; garbage JSON → 422.

## Gotchas

- Every error body must be `application/problem+json` — check `-i` output.
- Don't `pkill -f <script name>` from a command whose own command line
  contains that name; it kills your shell (exit 144).
