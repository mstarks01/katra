"""The ``read_image`` node: one model call that reads a diagram image into a
draft **Reading** (ADRs 0162, 0164), and the decode of an upload.

An upload calls :func:`upload_refusal`, then :func:`decode_upload`. The
check refuses a model that reads no image and an account whose token window
does not take a reading of the largest PNG that the decoder sends
(:meth:`~katra.jobs.WorkStore.reading_window`), so such an account decodes
nothing. The decode then refuses a bad image at once. The upload makes no
model call and reserves no tokens. The model reads a stored image only when
the analyst starts its reading.

Each decode runs in the decode turn of its owner
(:class:`~katra.reading_lifecycle.DecodeTurn`), which the caller takes after
the checks that come before it. The decode gives the turn back when its
thread ends, or at once where no decode starts.

:func:`read_image` does each step in this order, and code decides each step
but the reading itself:

1. It refuses a model that reads no image
   (:func:`~katra.model_gate.reads_images`).
2. It reserves the estimate of :func:`~katra.image_requests.reserved_tokens`
   from the Account's token window, in the same atomic step as a job's
   admission (:meth:`~katra.jobs.WorkStore.reserve_reading`), under a usage
   row of its own. The stored PNG is the decoder's output of the upload, so
   its header states the size that the decode sends
   (:func:`~katra.images.sent_bound`), and the estimate is for that size.
   The reservation comes before the decode, so a reading that a disabled
   account or a spent window refuses decodes nothing.
3. It decodes the image in the sandbox (:func:`~katra.images.decode_image`),
   off the event loop, on a pool of :data:`MAX_DECODES` threads. A decode can
   take 20 s and 512 MiB, and a cancelled request does not stop its thread,
   so the pool, not the request, holds the place until the decode ends.
4. It sends the PNG in the user message of
   :func:`~katra.image_requests.image_request`. The model fills
   :class:`~katra.readings.ImageRead`, a schema of closed sets.
5. It flattens the read off the event loop (:func:`~katra.readings.flatten`)
   and writes a ``draft`` reading row.
6. It settles the reservation: the measured usage replaces the estimate. A
   step before the call spends nothing, and a call that failed and measured
   nothing keeps the reservation.

Each refusal is a :class:`~katra.readings.ReadingRefusal` with a message for
the analyst and a cause. A missing decoder is an install fault, so it raises :class:`ImageReaderMissing`.
The decoder's own words go to the log only: an exploited decoder can write
them.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from google.adk.models.base_llm import BaseLlm
from pydantic import ValidationError

from katra.budgets import BudgetPolicy, measured_tokens
from katra.execution import event_attempts, event_reasks, event_usage
from katra.image_requests import image_request, reserved_tokens
from katra.images import (
    LARGEST_SENT,
    DecodedImage,
    DecodeOutcome,
    ImageDecoderMissing,
    ImageRefusal,
    Size,
    sent_bound,
)
from katra.model_gate import reads_images
from katra.model_tiers import READ_IMAGE_NODE, TierSelection
from katra.offline import LiveInferenceRefused
from katra.readings import (
    ImageFacts,
    ImageRead,
    ReadingRefusal,
    ReadingRow,
    TypedDfd,
    flatten,
    new_reading_id,
)
from katra.report import NodeRun
from katra.retry import RefusedCompletionError, TruncatedCompletionError, classify
from katra.sampling import TierSampling

if TYPE_CHECKING:
    from google.adk.models.llm_response import LlmResponse

    from katra.jobs import Admission, WorkStore
    from katra.reading_lifecycle import DecodeTurn

__all__ = [
    "MAX_DECODES",
    "Decoder",
    "ImageModel",
    "ImageReaderMissing",
    "decode_upload",
    "read_image",
    "reading_tokens",
    "upload_refusal",
]

logger = logging.getLogger(__name__)

#: The most image decodes that run at once in one process. Each decode may
#: use the 512 MiB address space of its sandbox row, so two hold 1 GiB at
#: most. A decode past the bound waits in the queue of the pool.
MAX_DECODES = 2

_decoder_pool = ThreadPoolExecutor(
    max_workers=MAX_DECODES, thread_name_prefix="image-decode"
)

#: The decode of one image in the sandbox: :func:`~katra.images.decode_image`
#: in the service.
Decoder = Callable[[bytes], DecodeOutcome]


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
    reading_id: str,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    reader: ImageModel,
    store: WorkStore,
    budget: BudgetPolicy,
    source_size: Size,
    turn: DecodeTurn,
    decode: Decoder,
    now: Callable[[], datetime],
) -> ReadingRow | ReadingRefusal:
    """Read the stored PNG ``data`` into the draft reading row
    ``reading_id`` for ``owner_id``. The caller makes the ID
    (:func:`~katra.readings.new_reading_id`), so a form can name a reading
    whose call still runs.

    A Files reading names its Owner File in ``owner_file_id``. A direct
    upload names its image in ``name``. The stored PNG is the shrunk one, so
    the caller passes the size of the upload in ``source_size``, and the row
    reports that size. The row is in ``store`` when this returns it.
    ``decode`` decodes the PNG in the held decode ``turn`` of ``owner_id``,
    and this gives the turn back. ``now`` dates the row. Raises
    :class:`ImageReaderMissing` where the decoder cannot run.
    """
    started: asyncio.Future[DecodeOutcome] | None = None
    try:
        tokens = reading_tokens(reader, sent_bound(data))
        if isinstance(tokens, ReadingRefusal):
            return tokens
        # Each call keeps its own usage row, so a second reading of one direct
        # upload, after a failure, reserves again under a new key.
        usage_id = new_reading_id()
        admission = await store.reserve_reading(
            usage_id, owner_id, tokens, budget=budget
        )
        if admission.outcome != "admitted":
            return _window_refusal(admission, tokens)
        started = _start_decode(data, turn, decode)
    finally:
        if started is None:
            turn.release()
    # No model call yet, so a refusal before the call spends nothing.
    measured: int | None = 0
    try:
        decoded = await _decode_outcome(started)
        if isinstance(decoded, ImageRefusal):
            # The PNG decoded once at upload, so this is a timeout, a crash
            # or the memory limit, which a second try can pass.
            return ReadingRefusal(decoded.message, "decode")
        decoded = dataclasses.replace(decoded, source_size=source_size)
        measured = None
        outcome = await _call(reader, decoded)
        if isinstance(outcome, ReadingRefusal):
            return outcome
        response, measured = outcome
        return await _kept(
            response,
            decoded,
            store=store,
            reading_id=reading_id,
            owner_id=owner_id,
            owner_file_id=owner_file_id,
            name=name,
            reader=reader,
            tokens=tokens,
            now=now,
        )
    finally:
        await store.settle_reading(
            usage_id,
            measured=measured,
            status="failed" if measured is None else "completed",
        )


def reading_tokens(reader: ImageModel, sent: Size) -> int | ReadingRefusal:
    """The estimate that one reading by ``reader`` of a PNG of the size
    ``sent`` reserves (:func:`~katra.image_requests.reserved_tokens`), or the
    refusal of a model that reads no image."""
    if not reads_images(reader.selection.vendor_entry, reader.selection.model):
        return ReadingRefusal(
            "The model of read_image reads no image, so the service reads no image.",
            "model",
        )
    output_bound = reader.sampling.max_output_tokens
    if output_bound is None:
        # katra.binding.fit_output_caps gives each binding a cap.
        raise ValueError(
            "read_image needs max_output_tokens in the sampling block of its"
            " binding, so that its reservation has a bound"
        )
    return reserved_tokens(reader.selection.vendor, output_bound, sent)


async def upload_refusal(
    owner_id: str,
    *,
    reader: ImageModel,
    store: WorkStore,
    budget: BudgetPolicy,
) -> ReadingRefusal | None:
    """Why the service refuses an upload of ``owner_id`` before its decode:
    a model that reads no image, or a token window that does not take the
    reading that the image needs. ``None`` where it takes the upload."""
    # The check runs before the decode, so the sent size is not known yet:
    # the check counts a reading of the largest PNG that the decoder sends.
    tokens = reading_tokens(reader, LARGEST_SENT)
    if isinstance(tokens, ReadingRefusal):
        return tokens
    admission = await store.reading_window(owner_id, tokens, budget=budget)
    if admission.outcome != "admitted":
        return _window_refusal(admission, tokens)
    return None


async def decode_upload(
    data: bytes, *, turn: DecodeTurn, decode: Decoder
) -> DecodedImage | ReadingRefusal:
    """The decoded PNG of the uploaded image ``data``, decoded by ``decode``
    in the held decode ``turn``, or the refusal of a bad image. It makes no
    model call and reserves no tokens. Raises :class:`ImageReaderMissing`
    where the decoder cannot run."""
    decoded = await _decode_outcome(_start_decode(data, turn, decode))
    if isinstance(decoded, ImageRefusal):
        return ReadingRefusal(decoded.message, "image")
    return decoded


def _start_decode(
    data: bytes, turn: DecodeTurn, decode: Decoder
) -> asyncio.Future[DecodeOutcome]:
    """Start the decode of ``data`` on the decoder pool. The decode gives
    ``turn`` back when its thread ends, and not when the request ends: a
    cancelled request does not stop its thread."""
    try:
        running = _decoder_pool.submit(decode, data)
    except BaseException:
        turn.release()
        raise
    running.add_done_callback(lambda _: turn.release_from_thread())
    started = asyncio.wrap_future(running)
    started.add_done_callback(_log_a_decode_fault)
    return started


def _log_a_decode_fault(decode: asyncio.Future[DecodeOutcome]) -> None:
    """Log the fault of a decode, whether or not a request still waits for
    it: an install fault with its words quoted as one value, because an
    exploited decoder can write them, and any other error by its type only.
    The read of the exception also stops asyncio from logging the words of a
    decode that no request waits for."""
    if decode.cancelled():
        return
    fault = decode.exception()
    if isinstance(fault, ImageDecoderMissing):
        logger.error("the image decoder cannot run: %r", str(fault))
    elif fault is not None:
        logger.error("an image decode failed (%s)", type(fault).__name__)


async def _decode_outcome(decode: asyncio.Future[DecodeOutcome]) -> DecodeOutcome:
    """The outcome of ``decode``. A cancel of the request leaves the decode
    to end in its thread."""
    try:
        return await asyncio.shield(decode)
    except ImageDecoderMissing:
        # _log_a_decode_fault logged the fault; the raise holds none of
        # its words.
        raise ImageReaderMissing(
            "the image decoder cannot run; see the log of the service"
        ) from None


def _window_refusal(admission: Admission, tokens: int) -> ReadingRefusal:
    """The refusal of a reading that the token window does not admit, in the
    words of the analyst who uploads an image. The job routes give their own
    words for the same outcomes, to the caller of a job."""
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
                image_request(decoded.png, reader.sampling), False
            )
        ]
    except LiveInferenceRefused:
        raise
    except RefusedCompletionError as exc:
        category = exc.refusal_category or "not stated"
        logger.warning("the model refused an image (category: %s)", category)
        return ReadingRefusal(
            f"The model refused to read the image (refusal category: {category}).",
            "refused",
        )
    except TruncatedCompletionError:
        logger.warning("the reading of an image passed max_output_tokens")
        return ReadingRefusal(
            "The reading is longer than the output limit of the model. Ask the"
            " operator to raise max_output_tokens of read_image.",
            "truncated",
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
    # The run exists so that measured_tokens, the one rule of a node's spend,
    # reads it; nothing records the run.
    run = NodeRun(
        node=READ_IMAGE_NODE,
        duration_ms=round((time.monotonic() - started) * 1000),
        usage=event_usage(last),
        attempts=event_attempts(last),
        reasks=event_reasks(last),
    )
    return last, measured_tokens([run])


async def _kept(
    response: LlmResponse,
    decoded: DecodedImage,
    *,
    store: WorkStore,
    reading_id: str,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    reader: ImageModel,
    tokens: int,
    now: Callable[[], datetime],
) -> ReadingRow | ReadingRefusal:
    """The draft row of ``response``, kept in ``store``, or why there is
    none. The store refuses a row that names another owner's file, or an
    image name that a Source refuses; the analyst
    gets a fixed message, and the log names the type of the error only."""
    row = await _draft(
        response,
        decoded,
        reading_id=reading_id,
        owner_id=owner_id,
        owner_file_id=owner_file_id,
        name=name,
        reader=reader,
        tokens=tokens,
        now=now,
    )
    if isinstance(row, ReadingRefusal):
        return row
    try:
        await store.add_reading(row)
    except ValueError as exc:
        logger.warning("the store refused a reading row (%s)", type(exc).__name__)
        return ReadingRefusal(
            "The service could not keep the reading. Check the file, then read"
            " the image again.",
            "store",
        )
    return row


async def _draft(
    response: LlmResponse,
    decoded: DecodedImage,
    *,
    reading_id: str,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    reader: ImageModel,
    tokens: int,
    now: Callable[[], datetime],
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
    try:
        return _row_of(
            dfd,
            response,
            decoded,
            reader,
            reading_id=reading_id,
            owner_id=owner_id,
            owner_file_id=owner_file_id,
            name=name,
            tokens=tokens,
            created_at=now(),
        )
    except ValueError as exc:
        logger.warning("a reading row does not validate (%s)", type(exc).__name__)
        return ReadingRefusal(
            "The service could not keep the reading. Read the image again.",
            "store",
        )


def _row_of(
    dfd: TypedDfd,
    response: LlmResponse,
    decoded: DecodedImage,
    reader: ImageModel,
    *,
    reading_id: str,
    owner_id: str,
    owner_file_id: str | None,
    name: str | None,
    tokens: int,
    created_at: datetime,
) -> ReadingRow:
    """The draft row of ``dfd``. Raises :class:`ValueError` where a field
    breaks a rule of the row."""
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
            source_size=decoded.source_size,
            sent_size=decoded.sent_size,
        ),
        reserved_tokens=tokens,
        created_at=created_at,
        confirmed_by=None,
        confirmed_at=None,
    )
