# 161. The image deletes the package files that the app does not load

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: [#2534](https://github.com/mstarks01/katra/issues/2534)
- **Relates to**: [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  which adds the image

## Context

The Python packages of the image took 289 MB before bytecode on 2026-12-04,
with no package excluded and no file deleted. Some wheels that katra needs
carry large files that the app never loads: litellm's Rust library, the web UI
of litellm's proxy server, the developer web UI of ADK, and the botocore models
of the AWS services that katra does not call. The lockfile cannot drop them,
because they ship inside the wheels.

A trace of each katra import (2026-12-04, offline) loaded none of these files.
The code of the libraries agrees:

- litellm's chat route runs Python only. The Rust library is optional: with
  no library, `litellm.rust_bridge.loader.get_native_bridge` returns `None`.
  Only OCR and Bedrock transcription require it, and katra calls neither.
- Only litellm's proxy server serves its UI and its Swagger files, and katra
  does not run the proxy server.
- Only the `adk web` command serves `google/adk/cli/browser`, and katra does
  not run the ADK command line.

`litellm/proxy/_experimental` holds the UI build in `out/`, and also the
Python code of litellm's MCP server. `litellm.cost_calculator`,
`litellm.llms` and `litellm.responses.utils` import that code at run time, so
the table lists `out/` only.

A second trace (2026-12-05, offline, with no network) recorded each file
under `site-packages` that each run-time path opens. An audit hook on `open`
and `strace` recorded the files, and the hook refused each socket connect.

| Path of the app | Files opened in `botocore/data` | Hugging Face tools opened |
|---|---|---|
| A Bedrock request through litellm | none | none |
| A token count of each model in `REFERENCE_MODELS` | none | none |
| A put through the `s3` object store, `api_key` mode | the `s3` model and four root files | none |
| A put through the `s3` object store, `iam` mode on a web identity | the `s3` and `sts` models and four root files | none |
| The `rds` IAM token of the database, on a web identity | the `rds` and `sts` models and four root files | none |

The four root files are `_retry.json`, `endpoints.json`, `partitions.json`
and `sdk-default-configuration.json`. litellm signs a Bedrock request with
`botocore.auth`, and sends it with `httpx`, so it loads no service model. The
default tiers name no model, so the token count uses the models of
`katra.conformance.REFERENCE_MODELS`. The token counter of litellm reads
the tiktoken files and the Anthropic tokenizer that litellm ships.

The credential chain of botocore also makes clients of `sso`, `sso-oidc`
and `signin`, for an SSO profile and a login profile. The `iam` mode of
Bedrock reads that chain, so the image keeps those models too.

For a model whose name holds `llama-2`, `llama-3` or a Cohere `command-r`
name, the token counter of litellm calls `tokenizers.Tokenizer.from_pretrained`,
and the binary of `tokenizers` downloads the tokenizer through
`huggingface_hub`. No model of `REFERENCE_MODELS` takes that path. When the
import of `huggingface_hub` fails, litellm catches the error and counts with
tiktoken. The offline trace gives that count with the Hugging Face tools
present too, because the download fails. katra itself counts no tokens.

Some packages that katra needs require a whole package that katra never
imports. litellm and `tokenizers` require `huggingface-hub`, which requires
`hf-xet`, `fsspec` and `tqdm`. `openai` requires `tqdm`, and no `openai` module
imports it. `google-adk` requires `graphviz` and `watchdog`, and only the
modules under `google/adk/cli` import them.

## Decision

**The table `[tool.katra.image-cuts]` in `pyproject.toml` holds each listed
path, with its reason.** A listed path is a path under `site-packages` that
the build deletes. The value of a key has one of two shapes:

- a string, the reason: the key lists the file or the folder at that path;
- a table of `reason` and `keep`: the key lists each folder inside the folder
  at that path, except the kept names. The files inside that folder stay.
  `keep` gives the reason for each kept name.

| Path | Size |
|---|---|
| `litellm/rust_bridge/_native.abi3.so` | 39.4 MB |
| `litellm/proxy/_experimental/out` | 16.5 MB |
| `litellm/proxy/swagger` | 1.7 MB |
| `google/adk/cli/browser` | 8.3 MB |
| each folder of `botocore/data`, except `s3`, `rds`, `sts`, `sso`, `sso-oidc` and `signin` | 16.4 MB, 425 folders |

The sizes are of litellm 1.104.0, google-adk 2.5.0 and botocore 1.43.89. The
keep table makes the rule for `botocore/data`, so the build also deletes the
model of each new service that a botocore update adds. A client of a new AWS
service in the app needs its name in the keep table:
`tests/test_container_image.py` holds the keep table to each call of the app
that starts a client of an AWS service.

The build keeps the `dist-info` folder of each changed package, so each
version pin stays visible to a scanner.

**`exclude-dependencies` in `[tool.uv]` of `pyproject.toml` holds each whole
package that katra does not use**: `huggingface-hub`, `hf-xet`, `fsspec`,
`tqdm`, `graphviz` and `watchdog`. uv leaves them out of the lockfile, so no
install from the lockfile has them: not the image, a checkout or CI. Three
limits follow:

- Only uv reads the list. An install of the katra wheel with pip brings the six
  packages.
- `pip check` reports `huggingface-hub`, `tqdm`, `graphviz` and `watchdog` as
  not installed.
- A litellm, openai or google-adk update can start to import one of the six. CI
  runs the full suite and the image checks without them. An import that they
  run, and that the library does not catch, fails with an error that names the
  module. The repair is to delete the package from the list and to lock again.
  An import that the library catches, as in the token counter of litellm, does
  not fail CI.

**`src/image_cuts.py` is the one reader of the table.** It uses only the
standard library. The `python-deps` stage of the `Dockerfile` copies it and
runs it after `uv sync`, in the same `RUN`. It stops the build, and deletes
nothing, where a key with a reason names no installed path, where a key with
a keep table or a kept name names no installed folder, where a value has
another shape or a blank reason, or where no listed path is installed. So a
package update that moves or removes a listed path fails the image job, and
the table does not keep a stale entry. A row of `ONE_READERS` in
`tests/test_one_reader_lints.py` refuses a second reader of the table key.

**The image job runs `tests/image_checks.py` in the built image, with no
network.** The script checks that no listed path is installed. Then it runs
the paths of the app that a deleted listed path can break: a scripted job
through the shipped graph, a diagram read, a Bedrock request through litellm,
a token count of each model of `REFERENCE_MODELS`, a put through the `s3`
object store in the `api_key` mode and in the `iam` mode on a web identity,
an `rds` IAM token on a web identity, and a `cloudsql` IAM token with a stubbed
refresh. Each AWS request and the Bedrock request go to a stub transport. So a
litellm, ADK or botocore update that starts to load a listed path fails the
image job. The path filter of the image job holds `tests/image_checks.py`, each
file of `tests/` that it imports, and `src/`.
`tests/test_image_checks.py` runs the same run-time checks in the offline
suite.

**The RECORD file of each changed package still lists the deleted files.**
A tool that checks an installed package against its RECORD file, and some
image scanners, can report the files as missing. `pip check` reads only the
dependencies of each package, so it does not report the deleted files.

## Considered options

- **Keep the files.** Rejected: they add about 66 MB to each image and serve
  no path of the app.
- **Delete the files in a `RUN` of the final stage.** Rejected: a delete in a
  later layer does not make the image smaller, and the final stage installs
  and runs nothing (ADR 0141).
- **Delete with `rm -rf`.** Rejected: `-f` hides a stale entry, so a listed
  path that a package update moved would stay in the list with no effect.
- **List each folder of `botocore/data` to delete.** Rejected: the list holds
  about 430 names, and a botocore update that adds a service adds a model that
  the list does not delete.
- **Keep only `bedrock-runtime`, `s3` and `sts`.** Rejected: the trace loads
  no `bedrock-runtime` model, and the `rds` IAM token loads the `rds` model.
- **Keep the Hugging Face tools in the lockfile, and delete their folders in
  the image.** Rejected: a checkout and CI then install packages that the image
  does not have.
- **Keep the Hugging Face tools.** Rejected: no path of the app loads them.
  Only a token count of a Llama or Cohere model downloads a tokenizer through
  them, and the image job runs with no network. A failed import gives the
  tiktoken count, as an offline download does.
- **Expand the table in the `Dockerfile` and again in the image check.**
  Rejected: two readers of one rule. The `Dockerfile` runs the module that the
  image check calls.
