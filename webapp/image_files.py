"""The diagram images of the Files section and of the analysis form, and the
review of their readings (ADR 0164).

An image upload keeps the decoded PNG as an Owner File and reads it at once
into a draft **Reading**. The review page mounts the reading editor on the
draft, or on the confirmed reading where the file holds no draft. The edits,
the confirm, the discard and "read again" write to the rows of the file.

Each route names the file in its path, so the guard checks the file's Account
before the route runs (ADR 0149). A route that names a reading also names its
file, and the store answers a reading of another file or another owner as a
missing one.

The direct upload of the analysis form keeps no file. Its route answers with
the new reading's ID at once, and the reading runs on the loop of the app, so
the form can show the state of each image and remove one whose call still
runs. The routes of the form name a reading alone; the store reads it under
the caller's account, and answers another account's reading, a reading of a
file and an expired one as a missing one.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import math
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from katra.authorization import caller_of, granted_owner
from katra.errors import refusal_text
from katra.image_reading import (
    ImageModel,
    ImageReaderMissing,
    KeepFile,
    ReadingRefusal,
    RefusalCause,
    read_image,
)
from katra.images import (
    BUILD_HINT,
    DECODE_TIMEOUT_SECONDS,
    DECODER,
    IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    TOO_LARGE_FILE,
    DecodedImage,
)
from katra.jobs import WorkStore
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
    DIRECT_READING_LIFETIME,
    NAME_MAX_CHARS,
    NotConfirmable,
    ReadingRow,
    TypedDfd,
    is_reading_id,
    new_reading_id,
)
from katra.system_model import ELEMENT_TYPE_NOUNS
from webapp.cell import Cell, Current
from webapp.login import NOT_FOUND, shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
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

#: The answer to an upload of the form past the readings that an owner can
#: hold: each one that runs, waits for its turn or failed.
FORM_READINGS_FULL = (
    "You have as many images that read or failed as an analysis takes. Remove"
    " one, or wait for one to end."
)

#: How long a reading of the form waits before it tries again, while a Files
#: upload or a "Read again" of the same account holds the account's one place
#: in the decode, and how many times it tries: half again the longest decode.
#: A decode that waits in the queue of the decoder pool first can hold the
#: place longer; the reading then fails with the busy message.
BUSY_WAIT_SECONDS = 0.5
BUSY_TRIES = math.ceil(1.5 * DECODE_TIMEOUT_SECONDS / BUSY_WAIT_SECONDS)

#: The answer of a reading of the form that failed with no refusal. The log
#: holds the type of the fault.
_READING_FAULT = "The service could not read the image. Remove it and try again."

#: Why image upload is off where the model of read_image reads no image.
NO_IMAGES = (
    "Image upload is off: the service cannot confirm that the model that reads"
    " diagram images reads images. An administrator can choose a model that"
    " reads images on the Settings page."
)
#: Why image upload is off where the image decoder is not built.
NO_DECODER_BUILT = (
    "Image upload is off: the image decoder of this service is not built. The"
    f" operator can {BUILD_HINT}."
)


def images_off() -> str:
    """Why image upload is off: the answer of each image route and the text
    of the Files page and the analysis form for a picked image."""
    return NO_IMAGES if DECODER.is_file() else NO_DECODER_BUILT


#: The answer where the decoder cannot run. The log holds the fault.
_NO_DECODER = "The service cannot read images now. Ask the operator."

#: The HTTP status of each refusal of a reading. The table answers for every
#: cause of :data:`~katra.image_reading.RefusalCause`.
REFUSAL_STATUS: dict[RefusalCause, int] = {
    "model": 409,
    "busy": 409,
    "image": 422,
    "file": 409,
    "window": 429,
    "vendor": 502,
    "no_dfd": 422,
    "schema": 502,
    "store": 409,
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
    return json_message(REFUSAL_STATUS[refusal.cause], refusal.message)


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


def add_image_file_routes(app: FastAPI, cell: Cell, store: WorkStore) -> None:
    """Add the image upload, the image and the routes of the review of its
    readings to ``app``."""

    async def read(
        data: bytes,
        reader: ImageModel,
        current: Current,
        request: Request,
        *,
        owner_file_id: str | None,
        keep_file: KeepFile | None,
        source_size: tuple[int, int] | None,
    ) -> ReadingRow | ReadingRefusal | Response:
        """The reading of ``data`` by ``reader`` for the grant's owner, or the
        answer of a service whose decoder cannot run."""
        try:
            return await read_image(
                data,
                reading_id=new_reading_id(),
                owner_id=granted_owner(request),
                owner_file_id=owner_file_id,
                name=None,
                reader=reader,
                store=store,
                budget=current.answers.budget,
                keep_file=keep_file,
                source_size=source_size,
            )
        except ImageReaderMissing:
            # image_reading logged the fault, quoted as one value.
            return json_message(503, _NO_DECODER)

    @app.post("/workspace/files/images")
    async def upload_image(request: Request) -> Response:
        """Keep an uploaded diagram image in the caller's Files as its decoded
        PNG, and read it at once into a draft reading (ADR 0164). The answer
        names the file, so the page opens its review."""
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
        reader = current.image_model
        if reader is None:
            return json_message(409, images_off())
        data = await _image_bytes(upload)
        if isinstance(data, Response):
            return data
        owner = granted_owner(request)
        kept: OwnerFile | None = None

        async def keep(image: DecodedImage) -> str | ReadingRefusal:
            nonlocal kept
            file = OwnerFile.create_image(
                owner_id=owner,
                name=upload.name,
                png=image.png,
                source_size=image.source_size,
            )
            match await store.add_image(file, image.png, limit=current.max_owner_files):
                case "added":
                    kept = file
                    return file.id
                case "name_in_use":
                    return ReadingRefusal(name_in_use(upload.name), "file")
                case "over_limit":
                    return ReadingRefusal(over_limit(current.max_owner_files), "file")

        outcome: ReadingRow | ReadingRefusal | Response | None = None
        try:
            outcome = await read(
                data,
                reader,
                current,
                request,
                owner_file_id=None,
                keep_file=keep,
                source_size=None,
            )
        finally:
            # A file whose reading failed goes, so an upload keeps a file only
            # with its reading. The delete runs to its end on a cancel too.
            if kept is not None and not isinstance(outcome, ReadingRow):
                with anyio.CancelScope(shield=True):
                    await store.delete_file(kept.id, owner)
        if isinstance(outcome, ReadingRefusal):
            return _refused(outcome)
        if not isinstance(outcome, ReadingRow):
            return outcome
        if kept is None:
            raise RuntimeError("the reading of an upload names no kept file")
        return JSONResponse(
            {"id": kept.id, "name": kept.name, "reading": reading_view(outcome)},
            status_code=201,
        )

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
        """The review page of the readings of an image file."""
        file = await store.image_file(file_id, granted_owner(request))
        if file is None:
            return json_message(404, _NO_SUCH_FILE)
        return response(
            shown(
                render(
                    _READING_PAGE,
                    _READING_GRANTS,
                    script=client_scripts(
                        "sidebar.js",
                        "service_answer.js",
                        "model_diagram.js",
                        "reading_editor.js",
                        "reading_review.js",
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

    @app.get("/workspace/files/{file_id}/readings")
    async def file_readings(file_id: str, request: Request) -> Response:
        """The readings of an image file: none, or its confirmed reading and
        its draft."""
        owner = granted_owner(request)
        if await store.image_file(file_id, owner) is None:
            return json_message(404, _NO_SUCH_FILE)
        rows = await store.file_readings(file_id, owner)
        return JSONResponse([reading_view(row) for row in rows])

    @app.post("/workspace/files/{file_id}/readings")
    async def read_again(file_id: str, request: Request) -> Response:
        """Read the image again into a draft beside the confirmed reading. A
        draft that the file holds goes in the same transaction (ADR 0164)."""
        current = cell.read()
        reader = current.image_model
        if reader is None:
            return json_message(409, images_off())
        found = await store.file_png(file_id, granted_owner(request))
        if found is None:
            return json_message(404, _NO_SUCH_FILE)
        file, png = found
        outcome = await read(
            png,
            reader,
            current,
            request,
            owner_file_id=file_id,
            keep_file=None,
            source_size=file.source_size,
        )
        if isinstance(outcome, ReadingRefusal):
            return _refused(outcome)
        if not isinstance(outcome, ReadingRow):
            return outcome
        return JSONResponse(reading_view(outcome), status_code=201)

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

    form_readings = _FormReadings()

    async def run_form_reading(
        reading_id: str, data: bytes, name: str, owner: str
    ) -> None:
        """Read the image of a direct upload into the row ``reading_id``.
        One owner's readings of the form run one at a time, in the order of
        their uploads. ``read_image`` decodes the image and calls the model in
        one call, and it refuses a second decode of an owner, so the turn
        covers the whole call: a second reading of the form then never meets
        that refusal. A reading that the form removed during its call deletes
        any row that it wrote before its turn ends, so the owner's next
        reading starts after the delete. No route of the form answers the
        reading while the entry is held. Where that delete fails, the entry
        goes and the row stays until the sweep of its lifetime, so its owner
        can read it again at its ID."""
        entry = form_readings.held[reading_id]
        outcome: ReadingRow | str | None = _READING_FAULT
        try:
            async with form_readings.turn(owner):
                try:
                    outcome = await read_form_image(
                        entry, reading_id, data, name, owner
                    )
                finally:
                    if entry.removed and isinstance(outcome, ReadingRow):
                        await delete_removed(reading_id, owner)
        finally:
            # A cancel, or a fault of the call, still ends the entry, so it
            # does not hold a place of the owner for ever. The release of the
            # turn does not suspend, so no request runs between the check of
            # the delete and the end of the entry: a remove sees the entry or
            # finds the row.
            if entry.removed or not isinstance(outcome, str):
                del form_readings.held[reading_id]
            else:
                entry.failure_message = outcome

    async def delete_removed(reading_id: str, owner: str) -> None:
        """Delete the row of a reading that the form removed during its call.
        The delete runs to its end on a cancel too. Where it fails, the row
        stays until the sweep of its lifetime."""
        try:
            with anyio.CancelScope(shield=True):
                await store.remove_direct_reading(reading_id, owner, datetime.now(UTC))
        except Exception as exc:  # noqa: BLE001 -- no request waits
            logger.error(
                "the delete of a removed reading failed (%s)", type(exc).__name__
            )

    async def read_form_image(
        entry: _FormReading, reading_id: str, data: bytes, name: str, owner: str
    ) -> ReadingRow | str | None:
        """The row of a direct upload's reading in its turn, or the message of
        its failure. ``None`` for a reading that the form removed before its
        turn, which spends nothing.

        A Files upload of the same account can hold the account's one place
        in the decode. The reading then waits and tries again, up to
        :data:`BUSY_TRIES` times. The refusal comes before the reservation,
        so a try that meets it spends nothing."""
        busy = _READING_FAULT
        for _ in range(BUSY_TRIES):
            if entry.removed:
                return None
            current = cell.read()
            reader = current.image_model
            if reader is None:
                return images_off()
            try:
                outcome = await read_image(
                    data,
                    reading_id=reading_id,
                    owner_id=owner,
                    owner_file_id=None,
                    name=name,
                    reader=reader,
                    store=store,
                    budget=current.answers.budget,
                    keep_file=None,
                    source_size=None,
                )
            except ImageReaderMissing:
                # image_reading logged the fault, quoted as one value.
                return _NO_DECODER
            except Exception as exc:  # noqa: BLE001 -- no request waits
                logger.error("a reading of the form failed (%s)", type(exc).__name__)
                return _READING_FAULT
            if not isinstance(outcome, ReadingRefusal):
                return outcome
            if outcome.cause != "busy":
                return outcome.message
            busy = outcome.message
            await asyncio.sleep(BUSY_WAIT_SECONDS)
        return busy

    @app.post("/workspace/readings")
    async def start_form_reading(request: Request) -> Response:
        """Start the reading of an image that the analysis form uploads, and
        answer with its reading ID at once (ADR 0164). The form asks for the
        state of the reading at ``GET /workspace/readings/{reading_id}``."""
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
        if current.image_model is None:
            return json_message(409, images_off())
        owner = granted_owner(request)
        data = await _image_bytes(upload)
        if isinstance(data, Response):
            return data
        reading_id = new_reading_id()
        # Each held reading keeps its image until its turn ends, so an owner
        # holds no more than an analysis takes. The admission counts and holds
        # in one step, so two requests cannot both pass on one count.
        if not form_readings.admit(
            reading_id,
            owner,
            current.answers.limits.max_sources,
            lambda: run_form_reading(reading_id, data, upload.name, owner),
        ):
            return json_message(429, FORM_READINGS_FULL)
        return JSONResponse({"id": reading_id}, status_code=202)

    async def held_direct(reading_id: str, request: Request) -> ReadingRow | None:
        """The caller's direct upload's reading ``reading_id``, or ``None``.
        ``None`` too while the form holds an entry of the reading: its call
        runs, it failed, or the form removed it. It does not ask the store."""
        owner = granted_owner(request)
        if not is_reading_id(reading_id) or form_readings.of(reading_id, owner):
            return None
        return await store.direct_reading(reading_id, owner, datetime.now(UTC))

    @app.get("/workspace/readings/{reading_id}")
    async def form_reading(reading_id: str, request: Request) -> Response:
        """The state of a reading of the form: ``reading`` while its call
        runs, ``failed`` with its message, or the reading row."""
        entry = form_readings.of(reading_id, granted_owner(request))
        if entry is not None:
            if entry.removed:
                return json_message(404, MISSING_DIAGRAM)
            if entry.failure_message is None:
                return JSONResponse({"id": reading_id, "state": "reading"})
            return JSONResponse(
                {"id": reading_id, "state": "failed", "message": entry.failure_message}
            )
        row = await held_direct(reading_id, request)
        if row is None:
            return json_message(404, MISSING_DIAGRAM)
        return JSONResponse(reading_view(row))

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
        """Remove a reading of the form at once (ADR 0164): its row, or its
        failure. A reading whose call runs deletes its row at the end. A
        reading of an Owner File stays."""
        owner = granted_owner(request)
        entry = form_readings.of(reading_id, owner)
        if entry is not None:
            if entry.removed:
                return json_message(404, MISSING_DIAGRAM)
            if entry.failure_message is None:
                entry.removed = True
            else:
                del form_readings.held[reading_id]
            return Response(status_code=204)
        if not is_reading_id(reading_id) or not await store.remove_direct_reading(
            reading_id, owner, datetime.now(UTC)
        ):
            return json_message(404, MISSING_DIAGRAM)
        return Response(status_code=204)


@dataclass
class _FormReading:
    """A reading of the form whose call runs, or that failed with no row."""

    owner_id: str
    started_at: datetime
    #: Whether the form removed the reading during its call.
    removed: bool = False
    #: The message of a reading that failed, for the form.
    failure_message: str | None = None


@dataclass
class _FormReadings:
    """The readings of the form that have no row: each one whose call runs,
    and each one that failed, until the form removes it or
    :data:`~katra.readings.DIRECT_READING_LIFETIME` passes. A process holds
    its own, as it holds the jobs that it runs."""

    held: dict[str, _FormReading] = field(default_factory=dict)
    _turns: dict[str, tuple[asyncio.Lock, int]] = field(default_factory=dict)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def admit(
        self,
        reading_id: str,
        owner_id: str,
        limit: int,
        run: Callable[[], Coroutine[object, object, None]],
    ) -> bool:
        """Hold the reading ``reading_id`` of ``owner_id`` and run ``run()``,
        where the owner holds fewer than ``limit`` readings: each one that
        runs, waits for its turn or failed. A failure older than the lifetime
        of a reading goes first. The step holds no ``await``, so no other
        request runs between the count and the hold."""
        now = datetime.now(UTC)
        for old in [
            key
            for key, entry in self.held.items()
            if entry.failure_message is not None
            and now >= entry.started_at + DIRECT_READING_LIFETIME
        ]:
            del self.held[old]
        if sum(entry.owner_id == owner_id for entry in self.held.values()) >= limit:
            return False
        self.held[reading_id] = _FormReading(owner_id=owner_id, started_at=now)
        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    def of(self, reading_id: str, owner_id: str) -> _FormReading | None:
        """The held reading ``reading_id`` of ``owner_id``, or ``None``:
        another owner's reading reads as a missing one. A removed entry is
        given, so that each route answers it as missing and never asks the
        store."""
        entry = self.held.get(reading_id)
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
    if current.image_model is None:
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
    reads = current.image_model is not None
    return {
        "reads_images": reads,
        "off": None if reads else images_off(),
        "extensions": list(IMAGE_EXTENSIONS),
        "max_bytes": MAX_IMAGE_BYTES,
        "format": IMAGE_FORMAT,
        "format_label": FORMAT_LABELS[IMAGE_FORMAT],
        "too_large": TOO_LARGE_FILE,
    }
