"""The diagram images of the Files section and the review of their readings
(ADR 0164).

An image upload keeps the decoded PNG as an Owner File and reads it at once
into a draft **Reading**. The review page mounts the reading editor on the
draft, or on the confirmed reading where the file holds no draft. The edits,
the confirm, the discard and "read again" write to the rows of the file.

Each route names the file in its path, so the guard checks the file's Account
before the route runs (ADR 0149). A route that names a reading also names its
file, and the store answers a reading of another file or another owner as a
missing one.
"""

from __future__ import annotations

import base64
import binascii
import logging
import math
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
    NAME_MAX_CHARS,
    NotConfirmable,
    ReadingRow,
    TypedDfd,
    is_reading_id,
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
from webapp.uploads import PAGE_SOURCE_LABELS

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

#: The answer where the read_image row does not state reads_images.
NO_IMAGES = (
    "This service reads no image: the model of read_image does not state"
    " reads_images. Ask the operator."
)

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


class _ReadingBody(BaseModel):
    """The body of an edit and of a confirm: the edited typed DFD. The
    reading's own rules refuse an emoji, a reference that names no item and a
    value outside its closed set."""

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


def _reading_file(file: OwnerFile) -> dict[str, object]:
    """What the review page reads of its file: the ID and the name, and the
    nouns and the limits that the reading editor takes."""
    return {
        "id": file.id,
        "name": file.name,
        "type_nouns": dict(ELEMENT_TYPE_NOUNS),
        "limits": {
            "items": MAX_ELEMENTS,
            "name": NAME_MAX_CHARS,
            "data": DATA_MAX_CHARS,
        },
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
            return json_message(409, NO_IMAGES)
        refusal = image_name_refusal(upload.name, page_labels=_RESERVED_NAMES)
        if refusal is not None:
            return json_message(400, refusal)
        try:
            data = await anyio.to_thread.run_sync(
                lambda: base64.b64decode(upload.data, validate=True)
            )
        except binascii.Error:
            return json_message(400, "The image did not arrive whole. Upload it again.")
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
            return json_message(409, NO_IMAGES)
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

    @app.put("/workspace/files/{file_id}/readings/{reading_id}")
    async def edit_reading(file_id: str, reading_id: str, request: Request) -> Response:
        """Write the edited reading to the draft. A confirmed reading takes
        an edit only with its confirm."""
        if not is_reading_id(reading_id):
            return json_message(404, _NO_SUCH_READING)
        body = await reading_body(request)
        row = await store.edit_reading(
            reading_id, file_id, granted_owner(request), body.dfd
        )
        if row is None:
            return json_message(404, _NO_SUCH_READING)
        return JSONResponse(reading_view(row))

    @app.post("/workspace/files/{file_id}/readings/{reading_id}/confirm")
    async def confirm_reading(
        file_id: str, reading_id: str, request: Request
    ) -> Response:
        """Confirm the edited reading. The confirm of a draft deletes the
        confirmed reading (ADR 0164). The server checks the reading again
        (:func:`~katra.readings.require_confirmable`) and refuses it with its
        reason."""
        if not is_reading_id(reading_id):
            return json_message(404, _NO_SUCH_READING)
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
            return json_message(404, _NO_SUCH_READING)
        return JSONResponse(reading_view(row))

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


class ImageUpload(TypedDict):
    """What the Files page reads of the image upload."""

    reads_images: bool
    extensions: list[str]
    max_bytes: int
    format: str
    format_label: str
    too_large: str


def image_upload_fields(current: Current) -> ImageUpload:
    """What the Files page reads of the image upload: whether the service
    reads images, the extensions that select the image upload, and the most
    bytes of an image."""
    return {
        "reads_images": current.image_model is not None,
        "extensions": list(IMAGE_EXTENSIONS),
        "max_bytes": MAX_IMAGE_BYTES,
        "format": IMAGE_FORMAT,
        "format_label": FORMAT_LABELS[IMAGE_FORMAT],
        "too_large": TOO_LARGE_FILE,
    }
