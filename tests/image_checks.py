"""The checks that run inside the built image (ADR 0161).

The image job of CI runs ``python -m tests.image_checks`` in a container of
the image, with this folder mounted at ``/app/tests`` and no network. A
listed path is a path under ``site-packages`` that the build deletes, as
:mod:`image_cuts` reads it from ``[tool.katra.image-cuts]`` in
``pyproject.toml``. The first check finds each listed path that is still
installed. The run-time checks run the paths of the app that a deleted listed
path can break. Each AWS request and each Bedrock request goes to a stub
transport, so no request leaves the process. The sandbox check runs a probe
in the place of the diagram reader, through the command of
:func:`~katra.diagrams.read_diagram` (ADR 0165).
``tests/test_image_checks.py`` runs the run-time checks on the installed
packages of the test suite, and ``tests/test_reader_sandbox.py`` runs the
sandbox check.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
import sys
import sysconfig
import tempfile
import zlib
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from botocore.awsrequest import AWSRequest, AWSResponse
from botocore.endpoint import Endpoint
from sqlalchemy.engine import make_url

from image_cuts import installed_cuts, read_cuts
from katra import diagrams, install_paths
from katra.conformance import REFERENCE_MODELS
from katra.diagrams import BUNDLE, DiagramRefusal, DiagramStructure, read_diagram
from katra.graph_state import CRITIC_ROLE, FrameworkNodes, Lane
from katra.images import DecodedImage, Size, decode_image
from katra.jobs import JobRecord, PipelineCompleted
from katra.objects import (
    OBJECT_BUCKET_VAR,
    OBJECT_CREDENTIALS_VAR,
    OBJECT_REGION_VAR,
    OBJECT_STORE_VAR,
    OBJECT_STORES,
)
from katra.s3_objects import S3ObjectStore
from katra.sources import Source
from katra.sql_store import DATABASE_IAM
from katra.store_settings import DATABASE_REGION_VAR
from katra.vendors import CredentialMode, vendor_for
from tests.factories import (
    CHECKOUT_ROOT,
    DESCRIPTION_TEXT,
    adk_runner,
    claims_json,
    emitted,
    sample_proposal,
    sample_ruling,
    sample_selection,
    scripted_pipeline,
    valid_model,
)

#: The region of the AWS requests. No request leaves the process.
_REGION = "us-east-1"

#: The answer of STS to ``AssumeRoleWithWebIdentity``: temporary credentials.
_ASSUMED_ROLE = (
    b'<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
    b"<AssumeRoleWithWebIdentityResult><Credentials>"
    b"<AccessKeyId>ASIAIMAGECHECK</AccessKeyId>"
    b"<SecretAccessKey>image-check</SecretAccessKey>"
    b"<SessionToken>image-check</SessionToken>"
    b"<Expiration>2099-01-01T00:00:00Z</Expiration>"
    b"</Credentials></AssumeRoleWithWebIdentityResult>"
    b"</AssumeRoleWithWebIdentityResponse>"
)


class ImageCheckFailed(RuntimeError):
    """A check in the image found a fault."""


def listed_paths() -> dict[str, object]:
    """The table of the listed paths, by its key."""
    return read_cuts(CHECKOUT_ROOT / "pyproject.toml")


def installed_listed_paths(site: Path) -> list[str]:
    """Each listed path that is still installed under ``site``."""
    return [
        path.relative_to(site).as_posix()
        for path in installed_cuts(site, listed_paths())
    ]


def check_that_no_listed_path_is_installed() -> None:
    kept = installed_listed_paths(Path(sysconfig.get_path("purelib")))
    if kept:
        raise ImageCheckFailed(f"the image still holds {kept}")


def run_a_scripted_job() -> None:
    """One job through the shipped graph, with a scripted model on each node:
    the extraction succeeds, one lane proposes a threat and the critic
    confirms it."""
    pipeline, _ = scripted_pipeline(
        {
            "extract": emitted(valid_model()),
            Lane("stride", "spoofing").node_name: claims_json(
                sample_proposal("S-01", "spoofing")
            ),
            FrameworkNodes("stride").node(CRITIC_ROLE): claims_json(
                sample_ruling("S-01")
            ),
        }
    )
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|image-check",
        sources=[Source.description(DESCRIPTION_TEXT)],
        system_name="Order Service",
        frameworks=sample_selection(),
    )
    record.transition("running")

    async def on_node(node: str) -> None:
        pass

    outcome = asyncio.run(adk_runner(pipeline).run(record, on_node))
    if not isinstance(outcome, PipelineCompleted):
        raise ImageCheckFailed(f"the scripted job did not complete: {outcome!r}")
    (analysis,) = outcome.report.analyses
    if [claim.id for claim in analysis.claims] != ["S-01"]:
        raise ImageCheckFailed(f"the scripted job reported {analysis.claims!r}")


def read_a_diagram() -> None:
    reading = read_diagram("flowchart LR\n  a --> b\n")
    if not isinstance(reading, DiagramStructure):
        raise ImageCheckFailed(f"the diagram reader answered {reading!r}")


def png_chunk(kind: bytes, body: bytes) -> bytes:
    """One PNG chunk: its length, its type, ``body`` and its CRC."""
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body))
    )


def decode_an_image() -> None:
    """The decoder writes a white PNG of 2 × 1 px as a PNG of the same size,
    in its sandbox (#2589)."""
    png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\x00" + b"\xff" * 6))
        + png_chunk(b"IEND", b"")
    )
    decoded = decode_image(png)
    if not isinstance(decoded, DecodedImage) or decoded.sent_size != Size(
        width=2, height=1
    ):
        raise ImageCheckFailed(f"the image decoder answered {decoded!r}")


#: A probe in the place of the diagram reader. It reads a JSON object on
#: stdin: the path of a secret, a loopback port, the process ID of the
#: service, and a ``native`` write. It tries each reach, and prints the error
#: code of each one, or ``reached``, as the reason of a refusal. Where
#: ``native`` is ``trace``, it only starts and stops a trace of V8, which
#: writes a trace log. It prints a line before the start, and the error
#: code where the start fails, so a Node that stops in the start ends with
#: that line. Where ``native`` is ``heap``, it only asks V8 for a
#: heap snapshot near the heap limit, and then fills the heap until Node
#: stops.
_PROBE = """\
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import v8 from "node:v8";
import dgram from "node:dgram";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { secret, port, service, native } = JSON.parse(fs.readFileSync(0, "utf8"));
if (native === "trace") {
  const pause = () => new Promise((resolve) => setTimeout(resolve, 200));
  const { createTracing } = require("node:trace_events");
  let tracing;
  console.log(JSON.stringify({ refused: "the start of the trace" }));
  try {
    tracing = createTracing({ categories: ["v8"] });
    tracing.enable();
  } catch (error) {
    const code = String(error.info?.code ?? error.code ?? error.message);
    console.log(JSON.stringify({ refused: `the start of the trace: ${code}` }));
    process.exit(0);
  }
  await pause();
  tracing.disable();
  await pause();
  console.log(JSON.stringify({ refused: "traced" }));
  process.exit(0);
}
if (native === "heap") {
  v8.setHeapSnapshotNearHeapLimit(1);
  const kept = [];
  for (;;) kept.push(new Array(1 << 16).fill(1.5));
}
const reaches = {};
const attempt = async (name, reach) => {
  try {
    await reach();
    reaches[name] = "reached";
  } catch (error) {
    reaches[name] = String(error.info?.code ?? error.code ?? error.message);
  }
};
await attempt("read its own bundle", () => fs.readFileSync(import.meta.filename));
await attempt("read secret.key", () => fs.readFileSync(secret));
await attempt("read the environment of the service",
  () => fs.readFileSync(`/proc/${service}/environ`));
await attempt("write a file",
  () => fs.writeFileSync(`${import.meta.dirname}/probe.txt`, "probe"));
await attempt("write a SQLite file", () => {
  const { DatabaseSync } = require("node:sqlite");
  new DatabaseSync(`${import.meta.dirname}/probe.db`).exec("CREATE TABLE t (a)");
});
await attempt("start a process",
  () => require("node:child_process").execFileSync("/bin/sh", ["-c", "true"]));
await attempt("start a worker", () => new Promise((resolve, reject) => {
  const worker = new (require("node:worker_threads").Worker)("0", { eval: true });
  worker.on("exit", resolve);
  worker.on("error", reject);
}));
await attempt("open a TCP socket", () => new Promise((resolve, reject) => {
  const socket = net.connect(port, "127.0.0.1", () => {
    socket.end();
    resolve();
  });
  socket.on("error", reject);
}));
await attempt("open a UDP socket", () => new Promise((resolve, reject) => {
  const socket = dgram.createSocket("udp4");
  socket.on("error", reject);
  socket.bind(0, "127.0.0.1", () => {
    socket.close();
    resolve();
  });
}));
await attempt("signal itself", () => process.kill(process.pid, 0));
await attempt("signal the service", () => process.kill(service, 0));
await attempt("set the priority of the service",
  () => os.setPriority(service, os.getPriority(service)));
console.log(JSON.stringify({ refused: JSON.stringify(reaches) }));
process.exit(0);
"""

#: What the probe reaches in the sandbox, by the error code of each refusal.
#: Node's permission model refuses each file outside the bundle's directory,
#: each process and each worker with ``ERR_ACCESS_DENIED``. Node loads no
#: ``node:sqlite``, so the reader opens no database file that the permission
#: model does not check. The permission model does not check the trace log
#: and the heap snapshot that Node writes in the working directory, so the
#: seccomp filter refuses each call that opens a file for a write, and
#: neither file exists. The filter refuses each socket with ``EACCES``, and a
#: signal to the service and a change of its priority with ``EPERM``.
_SANDBOX_REACHES = {
    "read its own bundle": "reached",
    "read secret.key": "ERR_ACCESS_DENIED",
    "read the environment of the service": "ERR_ACCESS_DENIED",
    "write a file": "ERR_ACCESS_DENIED",
    "write a SQLite file": "ERR_UNKNOWN_BUILTIN_MODULE",
    "start a process": "ERR_ACCESS_DENIED",
    "start a worker": "ERR_ACCESS_DENIED",
    "open a TCP socket": "EACCES",
    "open a UDP socket": "EACCES",
    "signal itself": "reached",
    "signal the service": "EPERM",
    "set the priority of the service": "EPERM",
    "write a trace log": "no file",
    "write a heap snapshot near the limit": "no file",
}

#: The end of the name of each file of a native write of the probe.
_NATIVE_WRITES = {
    "write a trace log": ".log",
    "write a heap snapshot near the limit": ".heapsnapshot",
}

#: The time limit of a run of the probe with a trace. Node can stay in the
#: start of a trace whose log it cannot open, so the run then ends at this
#: limit.
_TRACE_TIMEOUT_SECONDS = 3

#: The start of the reason where Node stops or fails in the start of the
#: trace.
_TRACE_START = "the start of the trace"


def check_that_the_reader_reaches_nothing_outside_its_bundle() -> None:
    """The probe runs through :func:`read_diagram` in the place of the
    bundle, beside a ``secret.key`` of the service user and a loopback port
    that the service listens on, and reaches only its own bundle and itself.
    A run with a trace and a run that fills the heap then write no file in
    the bundle's directory."""
    with (
        tempfile.TemporaryDirectory() as folder,
        socket.create_server(("127.0.0.1", 0)) as listener,
    ):
        root = Path(folder)
        bundle = root / BUNDLE
        bundle.parent.mkdir()
        bundle.write_text(_PROBE, encoding="utf-8")
        secret = root / "secret.key"
        secret.write_text("image-check", encoding="utf-8")
        secret.chmod(0o600)
        ask = {
            "secret": str(secret),
            "port": listener.getsockname()[1],
            "service": os.getpid(),
            "native": None,
        }
        with mock.patch.object(install_paths, "DEFAULT_DIAGRAM_READER_DIR", root):
            reading = read_diagram(json.dumps(ask))
            with mock.patch.object(
                diagrams, "READ_TIMEOUT_SECONDS", _TRACE_TIMEOUT_SECONDS
            ):
                traced = read_diagram(json.dumps(ask | {"native": "trace"}))
            filled = read_diagram(json.dumps(ask | {"native": "heap"}))
        written = sorted(
            path.name for path in bundle.parent.iterdir() if path != bundle
        )
    if not isinstance(reading, DiagramRefusal):
        raise ImageCheckFailed(f"the probe gave {reading!r}")
    try:
        reaches = json.loads(reading.refused)
    except json.JSONDecodeError:
        raise ImageCheckFailed(f"the probe gave {reading.refused!r}") from None
    # A timeout, a stop or a failure in the start, and a trace that ends,
    # each show that the probe reached the start of the trace, which opens
    # the log.
    trace_started = isinstance(traced, DiagramRefusal) and (
        traced.cause == "timeout"
        or traced.refused.startswith(_TRACE_START)
        or traced.refused == "traced"
    )
    if not trace_started:
        raise ImageCheckFailed(f"the probe with a trace gave {traced!r}")
    if not isinstance(filled, DiagramRefusal) or "ended with code" not in str(
        filled.refused
    ):
        raise ImageCheckFailed(f"the probe with a full heap gave {filled!r}")
    for reach, end in _NATIVE_WRITES.items():
        wrote = any(name.endswith(end) for name in written)
        reaches[reach] = "reached" if wrote else "no file"
    if reaches != _SANDBOX_REACHES:
        raise ImageCheckFailed(f"the probe reached {reaches}")
    if written:
        raise ImageCheckFailed(f"the probe wrote {written} beside its bundle")


def _converse_answer(request: httpx.Request) -> httpx.Response:
    """A Bedrock Converse answer of one word, if litellm signed the request."""
    if not request.headers.get("authorization", "").startswith("AWS4-HMAC-SHA256"):
        raise ImageCheckFailed("litellm sent a Bedrock request with no signature")
    return httpx.Response(
        200,
        json={
            "output": {"message": {"role": "assistant", "content": [{"text": "ok"}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        },
    )


def send_a_bedrock_request() -> None:
    """litellm builds, signs and sends one Bedrock request to a stub
    transport, and reads the answer."""
    # Deferred, so that ``katra.model_gate``, which the imports above reach,
    # pins the model-cost map of litellm before litellm loads.
    import litellm
    from litellm.llms.custom_httpx.http_handler import HTTPHandler

    client = HTTPHandler()
    client.client = httpx.Client(transport=httpx.MockTransport(_converse_answer))
    answer = litellm.completion(
        model=vendor_for("bedrock").prefix + REFERENCE_MODELS["bedrock"][0],
        messages=[{"role": "user", "content": "Answer with one word."}],
        aws_region_name=_REGION,
        aws_access_key_id="AKIAIMAGECHECK",
        aws_secret_access_key="image-check",
        client=client,
    )
    if answer.choices[0].message.content != "ok":
        raise ImageCheckFailed(f"litellm read the Bedrock answer as {answer!r}")


def count_the_tokens_of_each_reference_model() -> None:
    """litellm counts the tokens of one message for each reference model, by
    its router name and by its own name, with no download."""
    # Deferred, for the reason in :func:`send_a_bedrock_request`.
    import litellm

    messages = [{"role": "user", "content": "Count these words."}]
    for vendor, models in REFERENCE_MODELS.items():
        for model in models:
            for name in (vendor_for(vendor).prefix + model, model):
                if litellm.token_counter(model=name, messages=messages) < 1:
                    raise ImageCheckFailed(f"litellm counted no token for {name}")


class _Body:
    """The raw body of an answer, as botocore reads it."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def stream(self, **kwargs: Any) -> Iterator[bytes]:
        yield self._data


def _answer_aws(endpoint: Endpoint, request: AWSRequest) -> AWSResponse:
    """The answer of the stub transport to each botocore request: temporary
    credentials from STS, and an empty ``200`` to each other request that
    botocore signed."""
    if request.url.startswith("https://sts."):
        return AWSResponse(request.url, 200, {}, _Body(_ASSUMED_ROLE))
    if not request.headers.get("Authorization", b"").startswith(b"AWS4-HMAC-SHA256"):
        raise ImageCheckFailed(f"botocore sent {request.url} with no signature")
    return AWSResponse(request.url, 200, {}, _Body(b""))


@contextmanager
def _stub_web_identity(folder: Path) -> Iterator[None]:
    """A web identity of the platform, as an EKS pod gets it, in place of
    each AWS setting of the environment, and the stub transport for each
    botocore request."""
    token = folder / "web-identity-token"
    token.write_text("image-check", encoding="utf-8")
    env = {
        name: value for name, value in os.environ.items() if not name.startswith("AWS_")
    }
    env |= {
        "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/image-check",
        "AWS_WEB_IDENTITY_TOKEN_FILE": str(token),
        "AWS_CONFIG_FILE": str(folder / "config"),
        "AWS_SHARED_CREDENTIALS_FILE": str(folder / "credentials"),
        "AWS_REGION": _REGION,
    }
    with (
        mock.patch.dict(os.environ, env, clear=True),
        mock.patch.object(Endpoint, "_send", _answer_aws),
    ):
        yield


def _put_an_object(mode: CredentialMode) -> None:
    """The ``s3`` object store builds its client from the settings in the
    credential mode ``mode``, with a file for each setting that the mode
    reads, and puts one object through the stub transport."""
    with tempfile.TemporaryDirectory() as folder, _stub_web_identity(Path(folder)):
        env = {
            OBJECT_STORE_VAR: "s3",
            OBJECT_CREDENTIALS_VAR: mode,
            OBJECT_BUCKET_VAR: "katra-image-check",
            OBJECT_REGION_VAR: _REGION,
        }
        for var in OBJECT_STORES["s3"].mode_reads.get(mode, ()):
            key_file = Path(folder, var)
            key_file.write_text("image-check", encoding="utf-8")
            key_file.chmod(0o600)
            env[var] = str(key_file)
        store = S3ObjectStore.from_env(env)
        asyncio.run(store.put("image-check", b"image-check"))


def send_an_s3_request() -> None:
    """The ``api_key`` mode loads the s3 model."""
    _put_an_object(CredentialMode.API_KEY)


def send_an_s3_request_on_the_platform_identity() -> None:
    """The ``iam`` mode loads the s3 model, and the sts model, through which
    botocore exchanges the web identity for credentials."""
    _put_an_object(CredentialMode.IAM)


async def _awaited(token: Callable[[], Awaitable[str]]) -> str:
    """The token that the callable gives, in the shape that ``asyncio.run`` takes."""
    return await token()


def make_an_rds_token() -> None:
    """The ``rds`` IAM token of the database loads the rds model and the sts
    model, and botocore signs the token in the process."""
    url = make_url("postgresql+asyncpg://katra@db.image-check.internal:5432/katra")
    with tempfile.TemporaryDirectory() as folder, _stub_web_identity(Path(folder)):
        token = DATABASE_IAM["rds"].token(url, {DATABASE_REGION_VAR: _REGION})
        if "X-Amz-Signature=" not in asyncio.run(_awaited(token)):
            raise ImageCheckFailed("botocore made an rds token with no signature")


def make_a_cloudsql_token() -> None:
    """The ``cloudsql`` IAM token of the database loads the metadata server
    credential of google-auth and the transport of its refresh. The refresh
    itself is a stub, so no request leaves the process."""
    # Deferred, as in ``katra.gcp_identity``: google-auth is in an extra.
    import google.auth
    from google.auth import compute_engine

    def refresh(credentials: compute_engine.Credentials, request: object) -> None:
        credentials.token = "image-check"

    url = make_url("postgresql+asyncpg://katra@db.image-check.internal:5432/katra")
    with (
        mock.patch.object(
            google.auth, "default", lambda scopes: (compute_engine.Credentials(), None)
        ),
        mock.patch.object(compute_engine.Credentials, "refresh", refresh),
    ):
        token = DATABASE_IAM["cloudsql"].token(url, {})
        if asyncio.run(_awaited(token)) != "image-check":
            raise ImageCheckFailed("the cloudsql token is not the refreshed one")


#: Each path of the app that a deleted listed path can break, by the name that
#: the output prints.
RUN_TIME_CHECKS: dict[str, Callable[[], None]] = {
    "a scripted job completes": run_a_scripted_job,
    "the diagram reader reads a flowchart": read_a_diagram,
    "the image decoder decodes a PNG": decode_an_image,
    "litellm sends a Bedrock request": send_a_bedrock_request,
    "litellm counts the tokens of each reference model": (
        count_the_tokens_of_each_reference_model
    ),
    "the s3 object store sends a request": send_an_s3_request,
    "the s3 object store sends a request on the platform identity": (
        send_an_s3_request_on_the_platform_identity
    ),
    "the database gets an rds token": make_an_rds_token,
    "the database gets a cloudsql token": make_a_cloudsql_token,
}

#: Each check, by the name that the output prints, in the order it runs.
CHECKS: dict[str, Callable[[], None]] = {
    "no listed path is installed": check_that_no_listed_path_is_installed,
    **RUN_TIME_CHECKS,
    "the diagram reader reaches nothing outside its bundle": (
        check_that_the_reader_reaches_nothing_outside_its_bundle
    ),
}


def main() -> int:
    """Run each check, print one line for each, and return 1 on a fault."""
    failed = 0
    for name, check in CHECKS.items():
        try:
            check()
        except Exception as error:  # noqa: BLE001 - each fault is printed
            failed += 1
            print(f"FAIL {name}: {type(error).__name__}: {error}")
        else:
            print(f"pass {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
