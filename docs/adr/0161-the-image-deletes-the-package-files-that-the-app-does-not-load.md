# 161. The image deletes the package files that the app does not load

- **Status**: accepted
- **Date**: 2026-12-05
- **Effort**: [#2534](https://github.com/mstarks01/katra/issues/2534), stage 1
- **Relates to**: [ADR 0141](0141-the-public-origin-decides-the-network-posture.md),
  which adds the image

## Context

The Python packages of the image take 289 MB before bytecode. Some wheels
that katra needs carry large files that the app never loads: litellm's Rust
library, the web UI of litellm's proxy server, and the developer web UI of
ADK. The lockfile cannot drop them, because they ship inside the wheels.

A trace of each katra import (2026-12-04, offline) loaded none of these files.
The code of the two libraries agrees:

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

## Decision

**The table `[tool.katra.image-cuts]` in `pyproject.toml` holds each listed
path, with its reason.** A listed path is a path under `site-packages` that
the build deletes. The lockfile
does not change, so Dependabot and the version pins work as before.

| Path | Size (litellm 1.104.0, google-adk 2.5.0) |
|---|---|
| `litellm/rust_bridge/_native.abi3.so` | 39.4 MB |
| `litellm/proxy/_experimental/out` | 16.5 MB |
| `litellm/proxy/swagger` | 1.7 MB |
| `google/adk/cli/browser` | 8.3 MB |

**The `python-deps` stage of the `Dockerfile` deletes each path after
`uv sync`, in the same `RUN`.** `rm -r` runs without `-f`, so a listed path
that does not exist stops the build. A package update that moves or removes a
listed path fails the image job, and the table does not keep a stale entry.
An empty table stops the build too, because `xargs` then runs `rm` with no
path. `tests/test_image_checks.py` holds the table to at least one entry.

**The image job runs `tests/image_checks.py` in the built image, with no
network.** The script checks that no listed path is installed. Then it runs
the paths of the app that a deleted listed path can break: a scripted job
through the shipped graph, a diagram read, a Bedrock request through litellm
and a put through the `s3` object store. The two requests go to a stub
transport. So a litellm or ADK update that starts to load a listed path fails
the image job. The path filter of the image job holds `tests/image_checks.py`
and each file of `tests/` that it imports.
`tests/test_image_checks.py` runs the same run-time checks in the offline
suite.

**The RECORD file of each changed package still lists the deleted files.**
A tool that checks an installed package against its RECORD file, and some
image scanners, can report the files as missing. `pip check` reads only the
dependencies of each package, so it does not report them.

## Considered options

- **Keep the files.** Rejected: they add about 66 MB to each image and serve
  no path of the app.
- **Delete the files in a `RUN` of the final stage.** Rejected: a delete in a
  later layer does not make the image smaller, and the final stage installs
  and runs nothing (ADR 0141).
- **Delete with `rm -rf`.** Rejected: `-f` hides a stale entry, so a listed
  path that a package update moved would stay in the list with no effect.
- **Cut the botocore service models and the Hugging Face tools too.** Held for
  stage 2 of #2534: a run-time trace of a Bedrock job, an S3 save and a token
  count must first show which of those files load.
