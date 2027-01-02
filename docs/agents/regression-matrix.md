# Regression matrix: pipeline failures and the tests that hold them

This matrix lists each pipeline failure that a test holds. For each one it gives the
failure, where the evidence comes from, the contract, the production seam, the
expected outcome and the test. This file is the index. The rows are in the area
files.

Before you add a regression test:

1. Find the module or the file that your test holds in the table of areas.
2. Read that one area file, and look for a row that holds the same failure.
3. Add your row to that file.

Every test here runs without credentials and calls no model. A fixture test
runs in CI. An archive replay reads `evals/runs/`, which is not in git, so it
runs only as an offline command.

## The place of a row

- The first name in backticks in the Production seam cell of a row decides its
  area. Start the cell with the module that your test holds, and write its full
  name.
- An entry holds its own name and each name under it. `katra.graph` holds
  `katra.graph.model_nodes`, and `webapp/` holds `webapp.login`. A file and its
  dotted name are the same name.
- If two entries hold a name, the longer entry decides. So
  `webapp/static/dom.js` is in the area of `webapp/static/`.
- If no entry holds the module, add the module to the table, in the area whose
  description covers it. The lint refuses the row until the table holds the
  module.

A lint holds each row to its area. It also holds each test and each dotted name
to the tree. Nothing reads the Provenance column: it tells a reader where the
evidence came from.

## The areas

| Area file | What it covers | Modules and files |
|---|---|---|
| `docs/agents/regression-matrix/sources-and-text.md` | The text of a job and of a file: its characters, its sections, its quotes and its bounds | `katra.characters`, `katra.config_files`, `katra.credentials`, `katra.file_reads`, `katra.file_writes`, `katra.free_text`, `katra.grounding`, `katra.json_shape`, `katra.markdown_loader`, `katra.memo`, `katra.parsing`, `katra.references`, `katra.sections`, `katra.sequences`, `katra.sources` |
| `docs/agents/regression-matrix/system-model.md` | The **System Model**: its extraction, its merge, its validation and the facts that code adds | `katra.analysis`, `katra.capabilities`, `katra.capability_reader`, `katra.detected_facts`, `katra.domains`, `katra.element_hues`, `katra.extraction_gate`, `katra.field_capabilities`, `katra.merge`, `katra.mermaid`, `katra.mermaid_labels`, `katra.model_size`, `katra.protocol_defaults`, `katra.system_model`, `katra.tag_classification`, `katra.validation` |
| `docs/agents/regression-matrix/diagrams-and-readings.md` | Diagram text, diagram images, each **Reading**, and the sandbox of the parsers | `katra.cargo_build`, `katra.diagram_model`, `katra.diagrams`, `katra.host_needs`, `katra.image_reading`, `katra.image_requests`, `katra.images`, `katra.reading_lifecycle`, `katra.reading_origins`, `katra.readings`, `katra.sandbox`, `katra.sandbox_runner`, `diagram_reader/`, `image_decoder/` |
| `docs/agents/regression-matrix/claims-and-critic.md` | The **Framework Packages**, the drafts of the lanes, the merge of the drafts and the critic | `katra.actions`, `katra.assertion_use`, `katra.assertions`, `katra.bands`, `katra.basis`, `katra.candidates`, `katra.claim_identity`, `katra.claims`, `katra.coverage`, `katra.critic`, `katra.critic_round`, `katra.evidence`, `katra.fan_in`, `katra.fixes`, `katra.framework_config`, `katra.frameworks`, `katra.graph_api`, `katra.knowledge`, `katra.prompts`, `katra.rego_rules`, `katra.rule_input`, `rule_engine/`, `katra.scopes`, `katra.selection`, `katra.skills`, `katra.target_batches`, `frameworks/`, `prompts/`, `domains/` |
| `docs/agents/regression-matrix/questions-and-report.md` | The questions, the answers, the Controls of a job, and the report | `katra.answer_bodies`, `katra.answer_effects`, `katra.answer_forms`, `katra.answer_sets`, `katra.answer_shares`, `katra.answer_state`, `katra.carried_renames`, `katra.controls`, `katra.early_questions`, `katra.fact_answers`, `katra.fact_writes`, `katra.framework_views`, `katra.job_answers`, `katra.job_controls`, `katra.links`, `katra.newer_answers`, `katra.open_facts`, `katra.question_kinds`, `katra.question_lines`, `katra.questions`, `katra.report`, `katra.report_changes`, `katra.report_conditions`, `katra.report_marks`, `katra.view_frameworks` |
| `docs/agents/regression-matrix/model-calls.md` | The graph, and each model call: its request, its retries, its limits and its charge | `katra.batch_calls`, `katra.budgets`, `katra.call_metrics`, `katra.charges`, `katra.connect_limit`, `katra.engine`, `katra.execution`, `katra.graph`, `katra.graph_state`, `katra.job_deadline`, `katra.ladder`, `katra.node_requests`, `katra.offline`, `katra.pipeline`, `katra.preparation`, `katra.prompt_bounds`, `katra.prompt_cache`, `katra.provider`, `katra.refusal_categories`, `katra.resilience`, `katra.retry`, `katra.token_caps` |
| `docs/agents/regression-matrix/model-settings.md` | The **Vendors**, the model tiers, the build checks of a model, and the access test | `katra.binding`, `katra.certification`, `katra.conformance`, `katra.error_text`, `katra.identity`, `katra.model_gate`, `katra.model_tiers`, `katra.sampling`, `katra.smoke`, `katra.vendor_access`, `katra.vendors` |
| `docs/agents/regression-matrix/jobs-and-deployment.md` | The job store, the object store, the `/v1` API and the settings of a deployment | `katra.api`, `katra.aws_identity`, `katra.brand`, `katra.deployment`, `katra.errors`, `katra.gcp_identity`, `katra.gcs_objects`, `katra.install_paths`, `katra.job_state`, `katra.jobs`, `katra.log_lines`, `katra.migrations`, `katra.network`, `katra.objects`, `katra.owner_files`, `katra.owner_slots`, `katra.s3_objects`, `katra.secret_key`, `katra.settings_rows`, `katra.settings_variables`, `katra.sql_store`, `katra.store_backends`, `katra.store_settings`, `config/` |
| `docs/agents/regression-matrix/accounts-and-login.md` | The accounts, the first administrator, the Sessions, and each way to log in | `katra.account_model`, `katra.account_rows`, `katra.account_tables`, `katra.accounts`, `katra.code_revokes`, `katra.identity_sources`, `katra.install_setup`, `katra.invitations`, `katra.link_codes`, `katra.login_records`, `katra.passkeys`, `katra.sessions`, `katra.source_requests` |
| `docs/agents/regression-matrix/authorization-and-audit.md` | The Permissions, the Roles, the Teams, the `/v1` credentials, the rate limits and the Audit Records | `katra.audiences`, `katra.audit`, `katra.audit_records`, `katra.auth`, `katra.authorization`, `katra.machine_accounts`, `katra.principals`, `katra.rate_limit` |
| `docs/agents/regression-matrix/settings-page.md` | The Settings page of the web app, without its script | `webapp.deployment_settings`, `webapp.settings_page`, `webapp.settings_save`, `webapp.settings_view`, `webapp/settings.html` |
| `docs/agents/regression-matrix/web-app.md` | The other Python modules and HTML pages of the web app | `webapp/` |
| `docs/agents/regression-matrix/page-scripts.md` | The scripts and the styles of the pages | `webapp/static/` |
| `docs/agents/regression-matrix/evals.md` | The eval harness, the corpus tools and the load measurement | `evals/` |
| `docs/agents/regression-matrix/build-and-ci.md` | The lints, the shared test helpers, the workflows, the git hooks and the container image | `tests/`, `.github/`, `.githooks/`, `Dockerfile`, `.dockerignore`, `compose.yaml`, `pyproject.toml`, `image_cuts` |

## Questions with no oracle

These are semantic questions. No label or deterministic rule answers them, so
each one stays unverified. A passing test here does not answer them.

- **Unverified: whether a critic's verdict is right.** The tests check that a
  ruling reaches its list, not that the ruling is correct. #2270 audits the
  critic.
- **Unverified: whether a drop reason is the right reason.** The tests check
  that every drop has a recorded reason, not that the reason is true.
- **Unverified: whether a swap that moves its verdict is wrong.** The report is the only
  record of the critic's rulings. A claim whose verdict moved with it reads as
  the critic's ruling.
- **Unverified: whether a kept claim on a unit a Control row kept should have been
  returned.** The report holds only the units that assembly sent back.
- **Unverified: a request of an account that a delete removes while the request
  is in flight.** A submission, an Owner File upload or a Control insert that
  passed its session check before the delete commits finds no account row. The
  store raises `ValueError` ("holds no account"), so the request gets a `500`,
  and nothing changes in the store. The `500` stays by a ruling of the
  maintainer on #2444: a write for an owner with no account is a defect of the
  caller, and
  `test_job_store.py::TestAccounts::test_a_job_whose_owner_holds_no_account_is_a_defect` and
  `test_job_store.py::TestAccounts::test_a_file_whose_owner_holds_no_account_is_a_defect`
  hold that rule. No test makes the race happen.

## How to run it

- CI runs `tests/test_regression_matrix.py` and the other tests in the area
  files in the offline suite.
- The archive replays are offline commands. Set `KATRA_OFFLINE=1`; neither
  calls a model:
  - `uv run python -m evals.harness.run assembly <artifact>`
  - `uv run python -m evals.harness.run fan-in <artifact>`
