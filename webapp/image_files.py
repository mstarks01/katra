"""The diagram images of the Files section and of the analysis form, and the
reading and the review of each one (ADR 0164).

An image upload decodes the image at once, so a bad file fails at upload,
and makes no model call. A Files upload keeps the decoded PNG as an Owner
File. A direct upload of the analysis form keeps no file: the store keeps its
decoded PNG as an object under a new reading ID, until the reading writes its
row or one day passes. The store also keeps the failure of each last
reading, so a restart keeps the state of each image.

The model reads an image only on the analyst's action: a start route reads
where the one start rule (:func:`starts`) reads from the image's state.
The review page of a file starts its first reading when it opens. Each
reading runs on the loop of the app, and the page asks for its state. The
review mounts the reading editor on the draft, or on the confirmed reading
where the file holds no draft. The edits, the confirm, the discard and "read
again" write to the rows of the file.

Each route of a file names the file in its path, so the guard checks the
file's Account before the route runs (ADR 0149). A route that names a reading
also names its file, and the store answers a reading of another file or
another owner as a missing one.

The routes of the form name a reading alone; they read it under the caller's
account, and answer another account's reading, a reading of a file and an
expired one as a missing one.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict, TypeVar, cast

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from katra.authorization import caller_of, granted_owner
from katra.errors import refusal_text
from katra.image_reading import (
    ImageModel,
    ImageReaderMissing,
    decode_upload,
    read_image,
)
from katra.images import (
    DECODE_TIMEOUT_SECONDS,
    IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    TOO_LARGE_FILE,
    DecodedImage,
)
from katra.jobs import WorkStore, object_digest
from katra.model_size import MAX_ELEMENTS
from katra.owner_files import (
    FORMAT_LABELS,
    IMAGE_FORMAT,
    OwnerFile,
    image_name_refusal,
    name_in_use,
    over_limit,
)
from katra.readings import (
    DATA_MAX_CHARS,
    NAME_MAX_CHARS,
    DirectImage,
    NotConfirmable,
    ReadingRefusal,
    ReadingRefusalCause,
    ReadingRow,
    Size,
    TypedDfd,
    is_reading_id,
    new_reading_id,
)
from katra.system_model import ELEMENT_TYPE_NOUNS
from webapp.cell import Cell, Current, ImagesOff
from webapp.login import NOT_FOUND, shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    brand_of,
    client_scripts,
    escape,
    fields_refusal,
    json_message,
    model_body,
    render,
    response,
    script_json,
)
from webapp.uploads import PAGE_SOURCE_LABELS, UPLOAD_ACCEPT

logger = logging.getLogger(__name__)

_RESERVED_NAMES = frozenset(PAGE_SOURCE_LABELS.values())

#: The most bytes of the body of an image upload: the base64 text of an image
#: of :data:`~katra.images.MAX_IMAGE_BYTES`, and room for the name and the
#: JSON around it. A name of 200 characters is 1,200 bytes at most as JSON.
IMAGE_BODY_LIMIT = 4 * math.ceil(MAX_IMAGE_BYTES / 3) + 4_096

#: The answer to a route of a file that the caller's account does not hold:
#: the guard's answer to a missing file.
_NO_SUCH_FILE = NOT_FOUND["file"]
#: The answer to a route of a reading that the file does not hold.
_NO_SUCH_READING = (
    "This reading is no longer on the file. Reload the page to see its readings."
)

#: The answer to a route of the form whose reading the caller does not hold:
#: a missing, an expired, a foreign one, or a reading of a file.
MISSING_DIAGRAM = "This diagram is missing. Remove it, then add the image again."

#: The answer to an upload of the form past the images that an owner can
#: hold: each one that is stored, reads, waits for its turn or failed.
FORM_READINGS_FULL = (
    "You have as many images on the form as an analysis takes. Remove one to"
    " add another."
)

#: How long an upload or a reading waits before it tries again, while another
#: upload or reading of the same account holds the account's one place in the
#: decode, and how many times it tries: half again the longest decode. A
#: decode that waits in the queue of the decoder pool first can hold the
#: place longer; the upload or the reading then fails with the busy message.
BUSY_WAIT_SECONDS = 0.5
BUSY_TRIES = math.ceil(1.5 * DECODE_TIMEOUT_SECONDS / BUSY_WAIT_SECONDS)

#: The failure of a reading that failed with no refusal. The log holds the
#: type of the fault.
_READING_FAULT = ReadingRefusal(
    "The service could not read the image. Try again.", "fault"
)


#: The answer where the decoder cannot run. The log holds the fault.
_NO_DECODER = "The service cannot read images now. Ask the operator."

#: The HTTP status of each refusal of a reading. The table answers for every
#: cause of :data:`~katra.readings.ReadingRefusalCause`.
READING_REFUSAL_STATUS: dict[ReadingRefusalCause, int] = {
    "model": 409,
    "off": 409,
    "busy": 409,
    "image": 422,
    "decode": 503,
    "file": 409,
    "window": 429,
    "vendor": 502,
    "refused": 422,
    "truncated": 502,
    "no_dfd": 422,
    "schema": 502,
    "store": 409,
    "fault": 500,
}


class _ImageUpload(BaseModel):
    """The body of ``POST /workspace/files/images``: the name of the file
    and the bytes of the image as base64. The server decodes the image."""

    model_config = ConfigDict(extra="forbid")

    name: str
    data: str


async def _image_bytes(upload: _ImageUpload) -> bytes | Response:
    """The bytes of ``upload``, or the refusal of its name or of its data.
    The name becomes a Source label, so the rule of a label refuses it."""
    refusal = image_name_refusal(upload.name, page_labels=_RESERVED_NAMES)
    if refusal is not None:
        return json_message(400, refusal)
    try:
        return await anyio.to_thread.run_sync(
            lambda: base64.b64decode(upload.data, validate=True)
        )
    except binascii.Error:
        return json_message(400, "The image did not arrive whole. Upload it again.")


class _ReadingBody(BaseModel):
    """The body of an edit and of a confirm: the edited typed DFD. The
    reading's own rules refuse an emoji, a reference that names no item and a
    value outside its closed set. The store ignores the ``origin`` of each
    item and decides it (:func:`~katra.reading_origins.decided_origins`)."""

    model_config = ConfigDict(extra="forbid")

    dfd: TypedDfd


def reading_view(row: ReadingRow) -> dict[str, object]:
    """What the review page shows of a reading row: no owner ID."""
    image = row.image
    return {
        "id": row.id,
        "state": row.state,
        "dfd": row.dfd.model_dump(mode="json"),
        "model": image.model,
        "source_size": [image.source_size.width, image.source_size.height],
        "sent_size": [image.sent_size.width, image.sent_size.height],
    }


def _refused(refusal: ReadingRefusal) -> JSONResponse:
    """The answer of a reading that wrote no row. Its message is fixed text,
    but for the note of an image with no DFD, which the page shows as text."""
    return json_message(READING_REFUSAL_STATUS[refusal.cause], refusal.message)


#: The review page: sidebar, styles, the editor and its own fetches, and the
#: PNG of the file.
_READING_GRANTS = Grants(script=True, style=True, connect=True, image=True)

_READING_PAGE = (Path(__file__).parent / "file_reading.html").read_text(
    encoding="utf-8"
)


#: The limits that the reading editor takes.
READING_LIMITS = {
    "items": MAX_ELEMENTS,
    "name": NAME_MAX_CHARS,
    "data": DATA_MAX_CHARS,
}


def _reading_file(file: OwnerFile) -> dict[str, object]:
    """What the review page reads of its file: the ID and the name, and the
    nouns and the limits that the reading editor takes."""
    return {
        "id": file.id,
        "name": file.name,
        "type_nouns": dict(ELEMENT_TYPE_NOUNS),
        "limits": READING_LIMITS,
    }


def form_image_fields(current: Current) -> dict[str, object]:
    """What the analysis form reads of the image upload
    (``form_diagrams.js``): :func:`image_upload_fields`, the source limit
    that bounds the list of diagrams, and the nouns and the limits that the
    reading editor takes."""
    return {
        **image_upload_fields(current),
        "max_sources": current.answers.limits.max_sources,
        "type_nouns": dict(ELEMENT_TYPE_NOUNS),
        "limits": READING_LIMITS,
    }


#: The state of a stored diagram image (ADR 0164): ``unread`` where no
#: reading ran, ``reading`` while its call runs or waits for its turn,
#: ``failed`` where the last reading wrote no row, and ``read`` where the
#: store holds its reading row. The store holds each state but ``reading``,
#: so a restart keeps it.
ImageState = Literal["unread", "reading", "failed", "read"]
#: What a start asks for: the first reading of an image, a reading after a
#: failure ("Read again" of a failed image), or a new draft beside the
#: reading that an Owner File holds ("Read again" of a read file).
StartKind = Literal["first", "retry", "again"]

#: The states of an image that each kind of start reads from. No other
#: state starts a model call, so a second start, a reload of a page and a
#: reading that runs never read again, and only "Read again" reads a failed
#: image again. :func:`starts` is its one reader.
START_READS: dict[StartKind, frozenset[ImageState]] = {
    "first": frozenset({"unread"}),
    "retry": frozenset({"unread", "failed"}),
    "again": frozenset({"unread", "failed", "read"}),
}


def starts(kind: StartKind, state: ImageState, failure: ReadingRefusal | None) -> bool:
    """**The one start rule** of a reading: whether a start of ``kind``
    reads an image in ``state`` whose last reading failed with ``failure``.
    A failed image, which holds no reading, reads again only where its
    failure can give another outcome
    (:attr:`~katra.readings.ReadingRefusal.retry`), so a second model call
    never repeats a known outcome. A file that holds a reading reads again
    whatever the failure of its last "Read again": the model already found a
    DFD in the image."""
    if state not in START_READS[kind]:
        return False
    return state != "failed" or (failure is not None and failure.retry)


def read_again_kind(state: ImageState) -> StartKind:
    """The start that "Read again" of a Files image in ``state`` sends: a new
    draft beside the reading of a read file, else a retry."""
    return "again" if state == "read" else "retry"


def failure_view(failure: ReadingRefusal) -> dict[str, object]:
    """The fields of a failed reading in the answer of its state: the
    message, and whether "Read again" may read the image again. The page
    shows "Read again" only where ``retry`` is true."""
    return {"message": failure.message, "retry": failure.retry}


_Outcome = TypeVar("_Outcome")


async def _when_free(
    attempt: Callable[[], Awaitable[_Outcome | ReadingRefusal]],
) -> _Outcome | ReadingRefusal:
    """The outcome of ``attempt()``, tried again while it meets the busy
    refusal of a decode: another upload or reading of the same account holds
    the account's one place in the decode. It tries up to :data:`BUSY_TRIES`
    times. The refusal comes before any reservation, so a try that meets it
    spends nothing."""
    outcome = await attempt()
    for _ in range(BUSY_TRIES - 1):
        if not (isinstance(outcome, ReadingRefusal) and outcome.cause == "busy"):
            break
        await asyncio.sleep(BUSY_WAIT_SECONDS)
        outcome = await attempt()
    return outcome


@dataclass(frozen=True)
class _ReadTarget:
    """What one reading reads: the stored PNG, the size of its upload, the
    ID of the new row, and the Owner File or the image name that it names."""

    reading_id: str
    png: bytes
    source_size: Size
    owner_file_id: str | None
    name: str | None


def _image_reader(current: Current) -> ImageModel | Response:
    """The model that reads the images of ``current``, or the 409 answer of
    a route of an image where the service reads no image."""
    if isinstance(current.images, ImagesOff):
        return json_message(409, current.images.reason)
    return current.images


def stored_state(failure: ReadingRefusal | None, *, read: bool) -> ImageState:
    """The state of an image whose reading does not run: ``read`` where the
    store holds a reading row of it, else ``failed`` where it holds the
    failure of its last reading, else ``unread``."""
    if read:
        return "read"
    return "unread" if failure is None else "failed"


def add_image_file_routes(app: FastAPI, cell: Cell, store: WorkStore) -> None:
    """Add the image uploads, the image, the start of each reading and the
    routes of the review of the readings to ``app``."""

    async def decode(data: bytes, owner: str) -> DecodedImage | Response:
        """The decoded PNG of an upload, or the answer of its refusal. The
        decode makes no model call; an account whose window does not take a
        reading decodes nothing."""
        current = cell.read()
        reader = _image_reader(current)
        if isinstance(reader, Response):
            return reader
        try:
            outcome = await _when_free(
                lambda: decode_upload(
                    data,
                    owner,
                    reader=reader,
                    store=store,
                    budget=current.answers.budget,
                )
            )
        except ImageReaderMissing:
            # image_reading logged the fault, quoted as one value.
            return json_message(503, _NO_DECODER)
        if isinstance(outcome, ReadingRefusal):
            return _refused(outcome)
        return outcome

    @app.post("/workspace/files/images")
    async def upload_image(request: Request) -> Response:
        """Keep an uploaded diagram image in the caller's Files as its decoded
        PNG (ADR 0164). The decode refuses a bad image at once. The upload
        makes no model call: the review page of the file starts the
        reading."""
        current = cell.read()
        upload = await model_body(
            request,
            _ImageUpload,
            IMAGE_BODY_LIMIT,
            fields_refusal(
                _ImageUpload,
                "Expected a JSON object with a name and the data of an image.",
                refusal_text,
            ),
        )
        reader = _image_reader(current)
        if isinstance(reader, Response):
            return reader
        data = await _image_bytes(upload)
        if isinstance(data, Response):
            return data
        owner = granted_owner(request)
        decoded = await decode(data, owner)
        if isinstance(decoded, Response):
            return decoded
        file = OwnerFile.create_image(
            owner_id=owner,
            name=upload.name,
            png=decoded.png,
            source_size=decoded.source_size,
        )
        match await store.add_image(file, decoded.png, limit=current.max_owner_files):
            case "added":
                return JSONResponse({"id": file.id, "name": file.name}, status_code=201)
            case "name_in_use":
                return json_message(409, name_in_use(upload.name))
            case "over_limit":
                return json_message(409, over_limit(current.max_owner_files))

    @app.get("/workspace/files/{file_id}/image")
    async def file_image(file_id: str, request: Request) -> Response:
        """The decoded PNG of an image file, for the thumbnail of its review.
        The PNG is the decoder's output, so it holds no metadata."""
        found = await store.file_png(file_id, granted_owner(request))
        if found is None:
            return json_message(404, _NO_SUCH_FILE)
        _, png = found
        return Response(
            png,
            media_type="image/png",
            headers={"Content-Disposition": "inline", "Cache-Control": "no-store"},
        )

    @app.get("/files/{file_id}/reading", response_class=HTMLResponse)
    async def reading_page(file_id: str, request: Request) -> Response:
        """The review page of the readings of an image file. The page starts
        the first reading of a stored image."""
        file = await store.image_file(file_id, granted_owner(request))
        if file is None:
            return json_message(404, _NO_SUCH_FILE)
        return response(
            shown(
                render(
                    _READING_PAGE,
                    _READING_GRANTS,
                    brand=brand_of(request),
                    script=client_scripts(
                        "dom.js",
                        "sidebar.js",
                        "service_answer.js",
                        "model_diagram.js",
                        "reading_editor.js",
                        "reading_review.js",
                        "confirm_dialog.js",
                        "file_reading.js",
                    ),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                    file_name=escape(file.name),
                    reading_file=script_json(_reading_file(file)),
                ),
                request,
            )
        )

    readings = _RunningReadings()

    async def stored_file_state(
        file_id: str, owner: str
    ) -> tuple[ImageState, ReadingRefusal | None, list[ReadingRow]]:
        """The stored state of an image file (:func:`stored_state`), the
        failure of its last reading, and its reading rows."""
        rows = await store.file_readings(file_id, owner)
        failure = await store.file_read_failure(file_id, owner)
        return stored_state(failure, read=bool(rows)), failure, rows

    async def file_status(
        file_id: str, owner: str
    ) -> tuple[ImageState, ReadingRefusal | None, list[ReadingRow]]:
        """The state of an image file's reading, the failure of its last
        reading, and its reading rows: none, or its confirmed reading and its
        draft."""
        # The running reading first: a reading keeps its outcome in the
        # store before its entry ends, so a read of the store after the check
        # never misses that outcome.
        running = readings.of(file_id, owner) is not None
        state, failure, rows = await stored_file_state(file_id, owner)
        return ("reading" if running else state), failure, rows

    def file_view(
        state: ImageState, failure: ReadingRefusal | None, rows: list[ReadingRow]
    ) -> dict[str, object]:
        """The answer of the state that ``file_status`` gives. The message of
        the failed last reading shows beside the file's readings too, with
        ``retry``: whether the start that "Read again" sends in that state
        reads. Both are ``None`` where the last reading wrote a row, and
        while a reading runs."""
        shown: dict[str, object] = {"message": None, "retry": None}
        if state != "reading" and failure is not None:
            shown = {
                "message": failure.message,
                "retry": starts(read_again_kind(state), state, failure),
            }
        return {
            "state": state,
            **shown,
            "readings": [reading_view(row) for row in rows],
        }

    @app.get("/workspace/files/{file_id}/readings")
    async def file_readings(file_id: str, request: Request) -> Response:
        """The state of the reading of an image file, and its rows."""
        owner = granted_owner(request)
        if await store.image_file(file_id, owner) is None:
            return json_message(404, _NO_SUCH_FILE)
        return JSONResponse(file_view(*await file_status(file_id, owner)))

    async def start_file_reading(
        file_id: str, request: Request, kind: StartKind
    ) -> Response:
        """Start a reading of the image file ``file_id`` where the start rule
        (:func:`starts`) reads from its state, and answer with the state
        at once (202), or with the state alone where it does not (200)."""
        owner = granted_owner(request)
        if await store.image_file(file_id, owner) is None:
            return json_message(404, _NO_SUCH_FILE)
        current = cell.read()
        reader = _image_reader(current)
        if isinstance(reader, Response):
            return reader
        state, failure, rows = await file_status(file_id, owner)
        # The check of the running reading and the start run with no await
        # between them, so two starts never both pass. The turn checks the
        # stored state again, so a start that races the end of a reading
        # spends nothing.
        if readings.of(file_id, owner) is not None or not starts(kind, state, failure):
            return JSONResponse(file_view(state, failure, rows))
        readings.start(file_id, owner, lambda: run_reading(file_id, owner, kind))
        return JSONResponse(
            file_view(*await file_status(file_id, owner)), status_code=202
        )

    @app.post("/workspace/files/{file_id}/read")
    async def read_file(file_id: str, request: Request) -> Response:
        """Start the first reading of an image file that no reading read:
        the review page asks for it when it opens."""
        return await start_file_reading(file_id, request, "first")

    @app.post("/workspace/files/{file_id}/read-again")
    async def read_file_again(file_id: str, request: Request) -> Response:
        """Read an image file again after its reading failed. A file that
        holds a reading reads nothing here."""
        return await start_file_reading(file_id, request, "retry")

    @app.post("/workspace/files/{file_id}/readings")
    async def read_again(file_id: str, request: Request) -> Response:
        """Read the image again into a draft beside the confirmed reading. A
        draft that the file holds goes in the same transaction (ADR 0164)."""
        return await start_file_reading(file_id, request, "again")

    async def reading_body(request: Request) -> _ReadingBody:
        """The edited typed DFD of an edit or a confirm."""
        return await model_body(
            request,
            _ReadingBody,
            cell.read().body_limit(),
            fields_refusal(
                _ReadingBody, "Expected a JSON object with a reading.", refusal_text
            ),
        )

    async def edit(
        reading_id: str, file_id: str | None, request: Request, missing: str
    ) -> Response:
        """Write the edited reading to the draft ``reading_id`` of the file
        ``file_id``, or of a direct upload where ``file_id`` is ``None``.
        ``missing`` answers a reading that the caller does not hold."""
        body = await reading_body(request)
        row = await store.edit_reading(
            reading_id, file_id, granted_owner(request), body.dfd
        )
        if row is None:
            return json_message(404, missing)
        return JSONResponse(reading_view(row))

    async def confirm(
        reading_id: str, file_id: str | None, request: Request, missing: str
    ) -> Response:
        """Confirm the edited reading ``reading_id`` of the file ``file_id``,
        or of a direct upload where ``file_id`` is ``None``. The server
        checks the reading again (:func:`~katra.readings.require_confirmable`)
        and refuses it with its reason."""
        body = await reading_body(request)
        try:
            row = await store.confirm_reading(
                reading_id,
                file_id,
                granted_owner(request),
                body.dfd,
                confirmed_by=caller_of(request).account.owner_id,
                now=datetime.now(UTC),
            )
        except NotConfirmable as exc:
            return json_message(422, str(exc))
        if row is None:
            return json_message(404, missing)
        return JSONResponse(reading_view(row))

    @app.put("/workspace/files/{file_id}/readings/{reading_id}")
    async def edit_reading(file_id: str, reading_id: str, request: Request) -> Response:
        """Write the edited reading to the draft. A confirmed reading takes
        an edit only with its confirm."""
        if not is_reading_id(reading_id):
            return json_message(404, _NO_SUCH_READING)
        return await edit(reading_id, file_id, request, _NO_SUCH_READING)

    @app.post("/workspace/files/{file_id}/readings/{reading_id}/confirm")
    async def confirm_reading(
        file_id: str, reading_id: str, request: Request
    ) -> Response:
        """Confirm the edited reading. The confirm of a draft deletes the
        confirmed reading (ADR 0164)."""
        if not is_reading_id(reading_id):
            return json_message(404, _NO_SUCH_READING)
        return await confirm(reading_id, file_id, request, _NO_SUCH_READING)

    @app.delete("/workspace/files/{file_id}/readings/{reading_id}")
    async def discard_reading(
        file_id: str, reading_id: str, request: Request
    ) -> Response:
        """Discard the draft. The confirmed reading stays."""
        if not is_reading_id(reading_id) or not await store.discard_reading(
            reading_id, file_id, granted_owner(request)
        ):
            return json_message(404, _NO_SUCH_READING)
        return Response(status_code=204)

    async def run_reading(key: str, owner: str, kind: StartKind) -> None:
        """Read the image ``key``: a direct upload's reading ID, or an Owner
        File's ID. One owner's readings run one at a time, in the order of
        their starts. ``read_image`` decodes the image and calls the model in
        one call, and it refuses a second decode of an owner, so the turn
        covers the whole call. The store keeps the outcome: the row, or the
        failure. A reading that the form removed during its call deletes any
        row that it wrote before its turn ends, so the owner's next reading
        starts after the delete. No route of the form answers the reading
        while it runs. Where that delete fails, the row stays until the sweep
        of its lifetime."""
        entry = readings.running[key]
        outcome: ReadingRow | ReadingRefusal | None = _READING_FAULT
        try:
            async with readings.turn(owner):
                try:
                    outcome = await read_held(entry, key, owner, kind)
                    await keep_outcome(entry, key, owner, outcome)
                except Exception as exc:  # noqa: BLE001 -- no request waits
                    logger.error("a reading failed (%s)", type(exc).__name__)
                    await keep_outcome(entry, key, owner, _READING_FAULT)
        finally:
            # A cancel, or a fault of the call, still ends the entry. The last
            # check of ``removed`` in keep_outcome, the release of the turn and
            # this delete run with no await between them, so a remove during
            # the run sees the entry, and the run deletes the row it wrote.
            del readings.running[key]

    async def keep_outcome(
        entry: _Running,
        key: str,
        owner: str,
        outcome: ReadingRow | ReadingRefusal | None,
    ) -> None:
        """Keep the outcome of the reading of ``key`` in the store: the
        failure of its image, or the end of its stored image once its row is
        kept. A remove of the image can arrive during each write, so the
        last step checks ``removed`` again and deletes the row of a removed
        image. Each write runs to its end on a cancel too."""
        with anyio.CancelScope(shield=True):
            if entry.file:
                await store.set_file_read_failure(
                    key, owner, outcome if isinstance(outcome, ReadingRefusal) else None
                )
            elif isinstance(outcome, ReadingRefusal) and not entry.removed:
                await store.fail_direct_image(key, owner, outcome)
            elif isinstance(outcome, ReadingRow):
                if not entry.removed:
                    await store.remove_direct_image(key, owner)
                if entry.removed:
                    await delete_removed(key, owner)

    async def delete_removed(reading_id: str, owner: str) -> None:
        """Delete the row of a reading that the form removed during its call.
        Where the delete fails, the row stays until the sweep of its
        lifetime."""
        try:
            await store.remove_direct_reading(reading_id, owner, datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001 -- no request waits
            logger.error(
                "the delete of a removed reading failed (%s)", type(exc).__name__
            )

    async def read_target(
        key: str, owner: str, kind: StartKind, *, file: bool
    ) -> _ReadTarget | ReadingRefusal | None:
        """What the reading of ``key`` reads, in its turn. ``None`` where the
        start rule no longer reads from the stored state, or the image is
        gone: a reading of the image ended between the start and the turn,
        or the form removed it. The refusal of a file that is gone."""
        now = datetime.now(UTC)
        if file:
            state, failure, _ = await stored_file_state(key, owner)
            if not starts(kind, state, failure):
                return None
            found = await store.file_png(key, owner)
            if found is None:
                return ReadingRefusal(_NO_SUCH_FILE, "file")
            owner_file, png = found
            if owner_file.source_size is None:
                raise ValueError(
                    f"the image file {owner_file.id} holds no size of its upload"
                )
            return _ReadTarget(
                reading_id=new_reading_id(),
                png=png,
                source_size=owner_file.source_size,
                owner_file_id=owner_file.id,
                name=None,
            )
        held = await store.direct_image_png(key, owner, now)
        read = await store.direct_reading(key, owner, now) is not None
        if held is None or not starts(
            kind, stored_state(held[0].failure, read=read), held[0].failure
        ):
            return None
        image, png = held
        return _ReadTarget(
            reading_id=key,
            png=png,
            source_size=image.source_size,
            owner_file_id=None,
            name=image.name,
        )

    async def read_held(
        entry: _Running, key: str, owner: str, kind: StartKind
    ) -> ReadingRow | ReadingRefusal | None:
        """The row of the reading of ``key`` in its turn, or the refusal of
        its failure. ``None`` for a reading that spends nothing: the form
        removed it before its turn, or its image holds a reading now."""
        target = await read_target(key, owner, kind, file=entry.file)
        if not isinstance(target, _ReadTarget):
            return target

        async def attempt() -> ReadingRow | ReadingRefusal | None:
            if entry.removed:
                return None
            current = cell.read()
            reader = current.images
            if isinstance(reader, ImagesOff):
                return ReadingRefusal(reader.reason, "off")
            try:
                return await read_image(
                    target.png,
                    reading_id=target.reading_id,
                    owner_id=owner,
                    owner_file_id=target.owner_file_id,
                    name=target.name,
                    reader=reader,
                    store=store,
                    budget=current.answers.budget,
                    source_size=target.source_size,
                )
            except ImageReaderMissing:
                # image_reading logged the fault, quoted as one value.
                return ReadingRefusal(_NO_DECODER, "off")

        return await _when_free(attempt)

    @app.post("/workspace/readings")
    async def add_form_image(request: Request) -> Response:
        """Keep an image that the analysis form uploads, decoded, under a new
        reading ID (ADR 0164): its PNG goes to the object store, and its row
        lasts one day. The decode refuses a bad image at once. The upload
        makes no model call: ``POST /workspace/readings/{reading_id}/read``
        starts the reading."""
        current = cell.read()
        upload = await model_body(
            request,
            _ImageUpload,
            IMAGE_BODY_LIMIT,
            fields_refusal(
                _ImageUpload,
                "Expected a JSON object with a name and the data of an image.",
                refusal_text,
            ),
        )
        reader = _image_reader(current)
        if isinstance(reader, Response):
            return reader
        owner = granted_owner(request)
        data = await _image_bytes(upload)
        if isinstance(data, Response):
            return data
        decoded = await decode(data, owner)
        if isinstance(decoded, Response):
            return decoded
        image = DirectImage(
            id=new_reading_id(),
            owner_id=owner,
            name=upload.name,
            sha256=object_digest(decoded.png),
            source_size=decoded.source_size,
            created_at=datetime.now(UTC),
            failure=None,
        )
        limit = current.answers.limits.max_sources
        if await store.add_direct_image(image, decoded.png, limit=limit) != "added":
            return json_message(429, FORM_READINGS_FULL)
        return JSONResponse({"id": image.id, "state": "unread"}, status_code=201)

    async def held_direct(reading_id: str, request: Request) -> ReadingRow | None:
        """The caller's direct upload's reading ``reading_id``, or ``None``.
        ``None`` too while its reading runs or after the form removed it
        during the call. It does not ask the store then."""
        owner = granted_owner(request)
        if not is_reading_id(reading_id) or readings.of(reading_id, owner):
            return None
        return await store.direct_reading(reading_id, owner, datetime.now(UTC))

    async def direct_state(
        reading_id: str, request: Request
    ) -> ReadingRow | dict[str, object] | None:
        """The reading row of a direct upload, or its state with the message
        of a failure, or ``None`` for a missing one: removed, expired,
        another account's, or a reading of a file."""
        owner = granted_owner(request)
        if not is_reading_id(reading_id):
            return None
        entry = readings.of(reading_id, owner)
        if entry is not None:
            return None if entry.removed else {"id": reading_id, "state": "reading"}
        now = datetime.now(UTC)
        row = await store.direct_reading(reading_id, owner, now)
        if row is not None:
            return row
        image = await store.direct_image(reading_id, owner, now)
        if image is None:
            return None
        view: dict[str, object] = {
            "id": reading_id,
            "state": stored_state(image.failure, read=False),
        }
        if image.failure is not None:
            view |= failure_view(image.failure)
        return view

    def direct_answer(
        state: ReadingRow | dict[str, object] | None, status_code: int = 200
    ) -> Response:
        """The answer of a direct upload's state."""
        if state is None:
            return json_message(404, MISSING_DIAGRAM)
        if isinstance(state, ReadingRow):
            return JSONResponse(reading_view(state), status_code=status_code)
        return JSONResponse(state, status_code=status_code)

    @app.get("/workspace/readings/{reading_id}")
    async def form_reading(reading_id: str, request: Request) -> Response:
        """The state of a direct upload of the form: ``unread``, ``reading``,
        ``failed`` with its message, or the reading row."""
        return direct_answer(await direct_state(reading_id, request))

    async def start_direct_reading(
        reading_id: str, request: Request, kind: StartKind
    ) -> Response:
        """Start the reading of a direct upload where the start rule
        (:func:`starts`) reads from its state. The answer is the state,
        at once (202) where the reading starts."""
        owner = granted_owner(request)
        state = await direct_state(reading_id, request)
        if state is None or isinstance(state, ReadingRow):
            return direct_answer(state)
        current = cell.read()
        reader = _image_reader(current)
        if isinstance(reader, Response):
            return reader
        image = await store.direct_image(reading_id, owner, datetime.now(UTC))
        failure = None if image is None else image.failure
        # The check of the running reading and the start run with no await
        # between them, so two starts never both pass.
        if readings.of(reading_id, owner) is not None or not starts(
            kind, cast(ImageState, state["state"]), failure
        ):
            return direct_answer(await direct_state(reading_id, request))
        readings.start(reading_id, owner, lambda: run_reading(reading_id, owner, kind))
        return direct_answer({"id": reading_id, "state": "reading"}, 202)

    @app.post("/workspace/readings/{reading_id}/read")
    async def read_form_image(reading_id: str, request: Request) -> Response:
        """Start the first reading of a direct upload that no reading read."""
        return await start_direct_reading(reading_id, request, "first")

    @app.post("/workspace/readings/{reading_id}/read-again")
    async def read_form_image_again(reading_id: str, request: Request) -> Response:
        """Read a direct upload again after its reading failed."""
        return await start_direct_reading(reading_id, request, "retry")

    @app.put("/workspace/readings/{reading_id}")
    async def edit_form_reading(reading_id: str, request: Request) -> Response:
        """Write the edited reading to the draft of a direct upload."""
        if await held_direct(reading_id, request) is None:
            return json_message(404, MISSING_DIAGRAM)
        return await edit(reading_id, None, request, MISSING_DIAGRAM)

    @app.post("/workspace/readings/{reading_id}/confirm")
    async def confirm_form_reading(reading_id: str, request: Request) -> Response:
        """Confirm the edited reading of a direct upload. A confirmed reading
        takes a second confirm."""
        if await held_direct(reading_id, request) is None:
            return json_message(404, MISSING_DIAGRAM)
        return await confirm(reading_id, None, request, MISSING_DIAGRAM)

    @app.delete("/workspace/readings/{reading_id}")
    async def remove_form_reading(reading_id: str, request: Request) -> Response:
        """Remove a direct upload of the form at once (ADR 0164): its stored
        image and its failure, and its row. A reading whose call runs deletes
        its row at the end. A reading of an Owner File stays."""
        owner = granted_owner(request)
        if not is_reading_id(reading_id):
            return json_message(404, MISSING_DIAGRAM)
        entry = readings.of(reading_id, owner)
        if entry is not None:
            if entry.removed:
                return json_message(404, MISSING_DIAGRAM)
            # The reading deletes the row that it writes at its end.
            entry.removed = True
            await store.remove_direct_image(reading_id, owner)
            return Response(status_code=204)
        image = await store.remove_direct_image(reading_id, owner)
        row = await store.remove_direct_reading(reading_id, owner, datetime.now(UTC))
        if not image and not row:
            return json_message(404, MISSING_DIAGRAM)
        return Response(status_code=204)


@dataclass
class _Running:
    """A reading whose call runs or waits for its turn."""

    owner_id: str
    #: Whether the image is an Owner File, not a direct upload.
    file: bool
    #: Whether the form removed the image during its call.
    removed: bool = False


@dataclass
class _RunningReadings:
    """The readings whose call runs, by a direct upload's reading ID or by
    an Owner File's ID. A process holds its own, as it holds the jobs that it
    runs; the store holds the image and the outcome of each reading."""

    running: dict[str, _Running] = field(default_factory=dict)
    _turns: dict[str, tuple[asyncio.Lock, int]] = field(default_factory=dict)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def start(
        self,
        key: str,
        owner_id: str,
        run: Callable[[], Coroutine[object, object, None]],
    ) -> None:
        """Hold the reading of ``key`` of ``owner_id`` and run ``run()``. The
        caller checked the start rule with no ``await`` before this step."""
        self.running[key] = _Running(owner_id=owner_id, file=not is_reading_id(key))
        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def of(self, key: str, owner_id: str) -> _Running | None:
        """The running reading of ``key`` of ``owner_id``, or ``None``:
        another owner's reading reads as a missing one. A removed entry is
        given, so that each route answers it as missing."""
        entry = self.running.get(key)
        if entry is None or entry.owner_id != owner_id:
            return None
        return entry

    @asynccontextmanager
    async def turn(self, owner_id: str) -> AsyncIterator[None]:
        """Wait for the turn of ``owner_id``: one reading of an owner at a
        time, as the decode of an image takes one image of an owner."""
        lock, users = self._turns.get(owner_id, (asyncio.Lock(), 0))
        self._turns[owner_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._turns[owner_id]
            if users == 1:
                del self._turns[owner_id]
            else:
                self._turns[owner_id] = (lock, users - 1)


def upload_accept(current: Current) -> str:
    """The ``accept`` list of the upload input of the Files page and of the
    analysis form: the text formats, and each image extension where the
    service reads images."""
    if isinstance(current.images, ImagesOff):
        return UPLOAD_ACCEPT
    return UPLOAD_ACCEPT + escape("," + ",".join(IMAGE_EXTENSIONS))


class ImageUpload(TypedDict):
    """What the Files page and the analysis form read of the image upload."""

    reads_images: bool
    #: Why the pages take no image, where they take none.
    off: str | None
    extensions: list[str]
    max_bytes: int
    format: str
    format_label: str
    too_large: str


def image_upload_fields(current: Current) -> ImageUpload:
    """What the Files page and the analysis form read of the image upload:
    whether the service reads images, the extensions that select the image
    upload, the most bytes of an image, and why the pages take no image."""
    off = current.images if isinstance(current.images, ImagesOff) else None
    return {
        "reads_images": off is None,
        "off": None if off is None else off.reason,
        "extensions": list(IMAGE_EXTENSIONS),
        "max_bytes": MAX_IMAGE_BYTES,
        "format": IMAGE_FORMAT,
        "format_label": FORMAT_LABELS[IMAGE_FORMAT],
        "too_large": TOO_LARGE_FILE,
    }
