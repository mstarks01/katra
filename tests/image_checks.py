"""The checks that run inside the built image (ADR 0161).

The image job of CI runs ``python -m tests.image_checks`` in a container of
the image, with this folder mounted at ``/app/tests`` and no network. A
listed path is a key of ``[tool.katra.image-cuts]`` in ``pyproject.toml``:
a path under ``site-packages`` that the build deletes. The first check finds
each listed path that is still installed. The run-time checks run the paths
of the app that a deleted listed path can break. The two AWS requests go to a
stub transport, so no request leaves the process.
``tests/test_image_checks.py`` runs the run-time checks on the installed
packages of the test suite.
"""

from __future__ import annotations

import asyncio
import sys
import sysconfig
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
from botocore.awsrequest import AWSRequest, AWSResponse

from katra.conformance import REFERENCE_MODELS
from katra.diagrams import DiagramStructure, read_diagram
from katra.graph import CRITIC_ROLE, FrameworkNodes, Lane
from katra.jobs import JobRecord, PipelineCompleted
from katra.objects import (
    OBJECT_BUCKET_VAR,
    OBJECT_CREDENTIALS_VAR,
    OBJECT_REGION_VAR,
    OBJECT_STORE_VAR,
    S3_KEY_FILES,
)
from katra.s3_objects import S3ObjectStore
from katra.sources import Source
from katra.vendors import vendor_for
from tests.factories import (
    DESCRIPTION_TEXT,
    PROJECT_ROOT,
    adk_runner,
    claims_json,
    emitted,
    sample_proposal,
    sample_ruling,
    sample_selection,
    scripted_pipeline,
    valid_model,
)

#: The region of the two AWS requests. Neither request leaves the process.
_REGION = "us-east-1"


class ImageCheckFailed(RuntimeError):
    """A check in the image found a fault."""


def listed_paths() -> dict[str, str]:
    """Each listed path, with its reason."""
    with (PROJECT_ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["tool"]["katra"]["image-cuts"]


def installed_listed_paths(site: Path) -> list[str]:
    """Each listed path that is still installed under ``site``."""
    return [path for path in listed_paths() if (site / path).exists()]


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


class _EmptyBody:
    """The raw body of an answer with no content, as botocore reads it."""

    def stream(self, **kwargs: Any) -> Iterator[bytes]:
        yield b""


def _answer_s3(request: AWSRequest, **kwargs: Any) -> AWSResponse:
    """An empty ``200`` answer, if botocore signed the request."""
    if not request.headers.get("Authorization", b"").startswith(b"AWS4-HMAC-SHA256"):
        raise ImageCheckFailed("botocore sent an S3 request with no signature")
    return AWSResponse(request.url, 200, {}, _EmptyBody())


def send_an_s3_request() -> None:
    """The ``s3`` object store builds its client from the settings and puts
    one object through a stub transport."""
    with tempfile.TemporaryDirectory() as folder:
        env = {
            OBJECT_STORE_VAR: "s3",
            OBJECT_CREDENTIALS_VAR: "api_key",
            OBJECT_BUCKET_VAR: "katra-image-check",
            OBJECT_REGION_VAR: _REGION,
        }
        for argument, var in S3_KEY_FILES.items():
            key_file = Path(folder, argument)
            key_file.write_text("image-check", encoding="utf-8")
            key_file.chmod(0o600)
            env[var] = str(key_file)
        store = S3ObjectStore.from_env(env)
    store._client.meta.events.register("before-send.s3", _answer_s3)
    asyncio.run(store.put("image-check", b"image-check"))


#: Each path of the app that a deleted listed path can break, by the name that
#: the output prints.
RUN_TIME_CHECKS: dict[str, Callable[[], None]] = {
    "a scripted job completes": run_a_scripted_job,
    "the diagram reader reads a flowchart": read_a_diagram,
    "litellm sends a Bedrock request": send_a_bedrock_request,
    "the s3 object store sends a request": send_an_s3_request,
}

#: Each check, by the name that the output prints, in the order it runs.
CHECKS: dict[str, Callable[[], None]] = {
    "no listed path is installed": check_that_no_listed_path_is_installed,
    **RUN_TIME_CHECKS,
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
