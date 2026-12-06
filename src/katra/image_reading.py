"""The ``read_image`` node: one model call that reads a diagram image into a
draft **Reading** (ADRs 0162, 0164).

:func:`read_image` does each step in this order, and code decides each step
but the reading itself:

1. It refuses a model row that does not state ``reads_images``.
2. It decodes the image in the sandbox (:func:`~katra.images.decode_image`),
   off the event loop. A decode can take 20 s and 512 MiB, so
   :data:`MAX_DECODES` bounds how many run at once.
3. It reserves the estimate of :func:`~katra.image_requests.reserved_tokens`
   from the Account's token window, in the same atomic step as a job's
   admission (:meth:`~katra.jobs.WorkStore.reserve_reading`).
4. It sends the PNG in the user message of
   :func:`~katra.image_requests.image_request`. The model fills
   :class:`~katra.readings.ImageRead`, a schema of closed sets.
5. It flattens the read off the event loop (:func:`~katra.readings.flatten`)
   and writes a ``draft`` reading row.
6. It settles the reservation: the measured usage replaces the estimate. A
   call that failed and measured nothing keeps the reservation.

Each refusal is a :class:`ReadingRefusal` with a message for the analyst. A
missing decoder is an install fault, so it raises :class:`ImageReaderMissing`.
The decoder's own words go to the log only: an exploited decoder can write
them.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from google.adk.models.base_llm import BaseLlm
from pydantic import ValidationError

from katra.budgets import BudgetPolicy, measured_tokens
from katra.execution import event_attempts, event_reasks, event_usage
from katra.image_requests import READ_IMAGE_NODE, image_request, reserved_tokens
from katra.images import DecodedImage, ImageDecoderMissing, ImageRefusal, decode_image
from katra.model_tiers import TierSelection
from katra.offline import LiveInferenceRefused
from katra.readings import ImageFacts, ImageRead, ReadingRow, Size, flatten
from katra.report import NodeRun
from katra.retry import RefusedCompletionError, TruncatedCompletionError, classify
from katra.sampling import TierSampling

if TYPE_CHECKING:
    from google.adk.models.llm_response import LlmResponse

    from katra.jobs import Admission, WorkStore

__all__ = [
    "MAX_DECODES",
    "ImageModel",
    "ImageReaderMissing",
    "ReadingRefusal",
    "read_image",
]

logger = logging.getLogger(__name__)

#: The most image decodes that run at once in one process. Each decode may
#: use the 512 MiB address space of its sandbox row, so two hold 1 GiB at
#: most. A decode past the bound waits for a free place.
MAX_DECODES = 2

_decodes = asyncio.Semaphore(MAX_DECODES)

#: Why a reading did not give a draft row.
RefusalCause = Literal["model", "image", "window", "vendor", "no_dfd", "schema"]


@dataclass(frozen=True)
class ReadingRefusal:
    """A reading that wrote no row, the message for the analyst, and its
    cause."""

    message: str
    cause: RefusalCause


class ImageReaderMissing(RuntimeError):
    """An install fault: the image decoder is not built, or its sandbox
    cannot start. The message holds no word of the decoder."""


@dataclass(frozen=True)
class ImageModel:
    """The model that ``read_image`` runs on: the adapter of its binding, the
    model row and the sampling block of that binding."""

    model: BaseLlm
    selection: TierSelection
    sampling: TierSampling


async def read_image(
    data: bytes,
    *,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    reader: ImageModel,
    store: WorkStore,
    budget: BudgetPolicy,
) -> ReadingRow | ReadingRefusal:
    """Read the image ``data`` into a draft reading row for ``owner_id``.

    A Files reading names its Owner File in ``owner_file_id``. A direct
    upload names its image in ``name``. The row is in ``store`` when this
    returns it. Raises :class:`ImageReaderMissing` where the decoder cannot
    run.
    """
    if not reader.selection.reads_images:
        return ReadingRefusal(
            "The model of read_image does not state reads_images, so the"
            " service reads no image.",
            "model",
        )
    decoded = await _decode(data)
    if isinstance(decoded, ImageRefusal):
        return ReadingRefusal(decoded.message, "image")
    output_bound = reader.sampling.max_output_tokens
    if output_bound is None:
        # The build refuses such a binding (katra.binding).
        raise ValueError(
            "read_image needs max_output_tokens in the sampling block of its"
            " binding, so that its reservation has a bound"
        )
    tokens = reserved_tokens(reader.selection.vendor, decoded.sent_size, output_bound)
    reading_id = f"reading-{uuid4().hex}"
    admission = await store.reserve_reading(reading_id, owner_id, tokens, budget=budget)
    if admission.outcome != "admitted":
        return _window_refusal(admission, tokens)
    measured: int | None = None
    try:
        outcome = await _call(reader, decoded)
        if isinstance(outcome, ReadingRefusal):
            return outcome
        response, measured = outcome
        row = await _row(
            response,
            decoded,
            reading_id=reading_id,
            owner_id=owner_id,
            owner_file_id=owner_file_id,
            name=name,
            reader=reader,
            tokens=tokens,
        )
        if isinstance(row, ReadingRow):
            await store.add_reading(row)
        return row
    finally:
        await store.settle_reading(
            reading_id,
            measured=measured,
            status="failed" if measured is None else "completed",
        )


async def _decode(data: bytes) -> DecodedImage | ImageRefusal:
    """The decode of ``data`` in a worker thread, at most
    :data:`MAX_DECODES` at once."""
    async with _decodes:
        try:
            return await asyncio.to_thread(decode_image, data)
        except ImageDecoderMissing as exc:
            logger.error("the image decoder cannot run: %s", exc)
            raise ImageReaderMissing(
                "the image decoder cannot run; see the log of the service"
            ) from None


def _window_refusal(admission: Admission, tokens: int) -> ReadingRefusal:
    """The refusal of a reading that the token window does not admit."""
    match admission.outcome:
        case "over_owner_budget":
            message = (
                "Your account has used its tokens for this window. Read the image"
                " again later."
            )
        case "over_global_budget":
            message = (
                "The service has used its tokens for this window. Read the image"
                " again later."
            )
        case "account_disabled":
            message = "Your account is disabled."
        case _:
            raise RuntimeError(f"a reading reservation got {admission.outcome!r}")
    logger.warning(
        "a reading of %d tokens refused (%s): %d of %d tokens in the owner's"
        " window, %d across the deployment",
        tokens,
        admission.outcome,
        admission.owner_tokens,
        admission.max_owner_tokens,
        admission.global_tokens,
    )
    return ReadingRefusal(message, "window")


async def _call(
    reader: ImageModel, decoded: DecodedImage
) -> tuple[LlmResponse, int] | ReadingRefusal:
    """The model's last response to the image request, and its measured
    tokens, or the refusal of a failed call."""
    started = time.monotonic()
    try:
        responses = [
            response
            async for response in reader.model.generate_content_async(
                image_request(decoded.png, reader.sampling)
            )
        ]
    except LiveInferenceRefused:
        raise
    except RefusedCompletionError as exc:
        category = exc.refusal_category or "not stated"
        logger.warning("the model refused an image (category: %s)", category)
        return ReadingRefusal(
            f"The model refused to read the image (refusal category: {category}).",
            "vendor",
        )
    except TruncatedCompletionError:
        logger.warning("the reading of an image passed max_output_tokens")
        return ReadingRefusal(
            "The reading is longer than the output limit of the model. Ask the"
            " operator to raise max_output_tokens of read_image.",
            "vendor",
        )
    # The retry loop raises the exception of the provider library, and its
    # types have no common base below Exception. classify names the failure
    # by its type, never by its text, which can quote the request.
    except Exception as exc:  # noqa: BLE001 -- the comment above states why
        failure = classify(exc)
        logger.warning(
            "the model call of an image failed (%s: %s)",
            failure.kind.value,
            failure.detail,
        )
        return ReadingRefusal(
            f"The model service did not read the image ({failure.kind.value})."
            " Try again later, or ask the operator.",
            "vendor",
        )
    if not responses:
        return ReadingRefusal("The model gave no answer.", "vendor")
    last = responses[-1]
    run = NodeRun(
        node=READ_IMAGE_NODE,
        duration_ms=round((time.monotonic() - started) * 1000),
        usage=event_usage(last),
        attempts=event_attempts(last),
        reasks=event_reasks(last),
    )
    return last, measured_tokens([run])


async def _row(
    response: LlmResponse,
    decoded: DecodedImage,
    *,
    reading_id: str,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    reader: ImageModel,
    tokens: int,
) -> ReadingRow | ReadingRefusal:
    """The draft row of the model's answer ``response``, or why there is
    none: an image with no DFD, or an answer that breaks a rule of a
    reading."""
    parts = response.content.parts if response.content else None
    text = "".join(part.text for part in parts or () if part.text and not part.thought)
    try:
        read = ImageRead.model_validate_json(text)
    except ValidationError as exc:
        logger.warning(
            "the reading of an image does not fit ImageRead (%d errors)",
            exc.error_count(),
        )
        return ReadingRefusal(
            "The model's answer does not fit the schema of a reading.", "schema"
        )
    if read.outcome == "no_dfd":
        note = f" {read.note}" if read.note else ""
        return ReadingRefusal(
            f"The model found no data flow diagram ({read.reason}).{note}", "no_dfd"
        )
    try:
        dfd = await asyncio.to_thread(flatten, read)
    except ValueError as exc:
        # The text of the error can quote the model's names, so the log
        # names its type only.
        logger.warning(
            "the reading of an image does not flatten (%s)", type(exc).__name__
        )
        return ReadingRefusal(
            "The model's reading breaks a rule of a reading, such as two items"
            " with one name.",
            "schema",
        )
    return ReadingRow(
        id=reading_id,
        owner_id=owner_id,
        owner_file_id=owner_file_id,
        name=name,
        state="draft",
        dfd=dfd,
        image=ImageFacts(
            sha256=hashlib.sha256(decoded.png).hexdigest(),
            model=response.model_version or reader.selection.route,
            source_size=Size(
                width=decoded.source_size[0], height=decoded.source_size[1]
            ),
            sent_size=Size(width=decoded.sent_size[0], height=decoded.sent_size[1]),
        ),
        reserved_tokens=tokens,
        created_at=datetime.now(UTC),
        confirmed_by=None,
        confirmed_at=None,
    )
