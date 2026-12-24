"""The routes of the diagram images of the Files section and of the
analysis form, and of the review of each reading (ADR 0164).

:class:`~katra.reading_lifecycle.ReadingLifecycle` holds the life of each
reading: the uploads, the start rule, the run, the turns of an owner, the
confirm and the remove. A route parses its request, finds the owner and the
item, and gives the HTTP answer of the outcome. The edit of a draft goes to
the store.

Each route of a file names the file in its path, so the guard checks the
file's Account before the route runs (ADR 0149). A route that names a reading
also names its file, and the store answers a reading of another file or
another owner as a missing one.

The routes of the form name a reading alone; they read it under the caller's
account, and answer another account's reading, a reading of a file and an
expired one as a missing one.
"""

from __future__ import annotations

import base64
import binascii
import math
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TypedDict

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from katra.authorization import caller_of, granted_owner
from katra.errors import refusal_text
from katra.image_reading import Decoder, ImageReaderMissing
from katra.images import (
    DECODER_FORMAT_WORDS,
    IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    TOO_LARGE_FILE,
)
from katra.jobs import WorkStore
from katra.model_size import DATA_DESCRIPTION_MAX_CHARS, MAX_ELEMENTS, NAME_MAX_CHARS
from katra.owner_files import (
    FORMAT_LABELS,
    IMAGE_FORMAT,
    FileFormat,
    OwnerFile,
    image_name_refusal,
    name_in_use,
    over_limit,
)
from katra.reading_lifecycle import (
    NO_DECODER,
    FileStatus,
    ImageSettings,
    ImageStatus,
    ReadingLifecycle,
    StartKind,
    read_again_kind,
    starts,
)
from katra.readings import (
    DirectImage,
    NotConfirmable,
    ReadingRefusal,
    ReadingRefusalCause,
    ReadingRow,
    TypedDfd,
    is_reading_id,
)
from katra.sources import FORMATS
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
from webapp.uploads import PAGE_SOURCE_LABELS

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
    reading's own rules refuse a text that is not a plain name
    (:func:`~katra.characters.plain_name`), a reference that names no item
    and a value outside its closed set. The store ignores the ``origin`` of each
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
    "data": DATA_DESCRIPTION_MAX_CHARS,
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


def failure_view(failure: ReadingRefusal) -> dict[str, object]:
    """The fields of a failed reading in the answer of its state: the
    message, and whether "Read again" may read the image again. The page
    shows "Read again" only where ``retry`` is true."""
    return {"message": failure.message, "retry": failure.retry}


def _file_view(status: FileStatus) -> dict[str, object]:
    """The answer of the state of an image file's reading. The message of
    the failed last reading shows beside the file's readings too, with
    ``retry``: whether the start that "Read again" sends in that state
    reads. Both are ``None`` where the last reading wrote a row, and while a
    reading runs."""
    shown: dict[str, object] = {"message": None, "retry": None}
    if status.state != "reading" and status.failure is not None:
        shown = {
            "message": status.failure.message,
            "retry": starts(
                read_again_kind(status.state), status.state, status.failure
            ),
        }
    return {
        "state": status.state,
        **shown,
        "readings": [reading_view(row) for row in status.rows],
    }


def _direct_answer(
    reading_id: str, status: ReadingRow | ImageStatus | None, status_code: int = 200
) -> Response:
    """The answer of a direct upload's state: the reading row, or the state
    with the message of a failure, or the answer to a missing diagram."""
    if status is None:
        return json_message(404, MISSING_DIAGRAM)
    if isinstance(status, ReadingRow):
        return JSONResponse(reading_view(status), status_code=status_code)
    view: dict[str, object] = {"id": reading_id, "state": status.state}
    if status.failure is not None:
        view |= failure_view(status.failure)
    return JSONResponse(view, status_code=status_code)


def image_settings(current: Current) -> ImageSettings | ReadingRefusal:
    """What a reading of ``current`` runs on, or the refusal of the cause
    ``off`` where the service reads no image."""
    if isinstance(current.images, ImagesOff):
        return ReadingRefusal(current.images.reason, "off")
    return ImageSettings(current.images, current.answers.budget)


def add_image_file_routes(
    app: FastAPI, cell: Cell, store: WorkStore, *, decode: Decoder
) -> None:
    """Add the image uploads, the image, the start of each reading and the
    routes of the review of the readings to ``app``. ``decode`` decodes each
    image in the sandbox."""
    readings = ReadingLifecycle(store, lambda: image_settings(cell.read()), decode)

    async def upload_body(request: Request) -> _ImageUpload:
        """The name and the data of an image upload."""
        return await model_body(
            request,
            _ImageUpload,
            IMAGE_BODY_LIMIT,
            fields_refusal(
                _ImageUpload,
                "Expected a JSON object with a name and the data of an image.",
                refusal_text,
            ),
        )

    async def held_upload(
        request: Request,
        add: Callable[[str, _ImageUpload, bytes, Current], Awaitable[Response]],
    ) -> Response:
        """The answer of an image upload. The upload holds the upload slot of
        its owner from before the body read to the end, and refuses where
        image upload is off or the bytes are not an image. ``add`` keeps the
        image of ``owner`` and gives the answer."""
        current = cell.read()
        owner = granted_owner(request)
        with readings.uploads.hold(owner) as busy:
            if busy is not None:
                return _refused(busy)
            upload = await upload_body(request)
            if isinstance(off := image_settings(current), ReadingRefusal):
                return _refused(off)
            data = await _image_bytes(upload)
            if isinstance(data, Response):
                return data
            try:
                return await add(owner, upload, data, current)
            except ImageReaderMissing:
                # image_reading logged the fault, quoted as one value.
                return json_message(503, NO_DECODER)

    @app.post("/workspace/files/images")
    async def upload_image(request: Request) -> Response:
        """Keep an uploaded diagram image in the caller's Files as its decoded
        PNG (ADR 0164). The decode refuses a bad image at once. The upload
        makes no model call: the review page of the file starts the
        reading."""
        return await held_upload(request, _file_image_answer)

    async def _file_image_answer(
        owner: str, upload: _ImageUpload, data: bytes, current: Current
    ) -> Response:
        limit = current.max_owner_files
        added = await readings.add_file_image(owner, upload.name, data, limit=limit)
        match added:
            case OwnerFile():
                return JSONResponse(
                    {"id": added.id, "name": added.name}, status_code=201
                )
            case ReadingRefusal():
                return _refused(added)
            case "name_in_use":
                return json_message(409, name_in_use(upload.name))
            case "over_limit":
                return json_message(409, over_limit(limit))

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

    @app.get("/workspace/files/{file_id}/readings")
    async def file_readings(file_id: str, request: Request) -> Response:
        """The state of the reading of an image file, and its rows."""
        owner = granted_owner(request)
        if await store.image_file(file_id, owner) is None:
            return json_message(404, _NO_SUCH_FILE)
        return JSONResponse(_file_view(await readings.file_status(file_id, owner)))

    async def start_file_reading(
        file_id: str, request: Request, kind: StartKind
    ) -> Response:
        """Start a reading of the image file ``file_id`` where the start rule
        reads from its state, and answer with the state at once (202), or
        with the state alone where it does not (200)."""
        owner = granted_owner(request)
        if await store.image_file(file_id, owner) is None:
            return json_message(404, _NO_SUCH_FILE)
        if isinstance(off := image_settings(cell.read()), ReadingRefusal):
            return _refused(off)
        started, status = await readings.start_file(file_id, owner, kind)
        if not started:
            return JSONResponse(_file_view(status))
        return JSONResponse(
            _file_view(await readings.file_status(file_id, owner)), status_code=202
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
        checks the reading again (:func:`~katra.readings.confirmed`)
        and refuses it with its reason."""
        body = await reading_body(request)
        try:
            row = await readings.confirm(
                reading_id,
                file_id,
                granted_owner(request),
                body.dfd,
                confirmed_by=caller_of(request).account.owner_id,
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
        if not await readings.discard(reading_id, file_id, granted_owner(request)):
            return json_message(404, _NO_SUCH_READING)
        return Response(status_code=204)

    @app.post("/workspace/readings")
    async def add_form_image(request: Request) -> Response:
        """Keep an image that the analysis form uploads, decoded, under a new
        reading ID (ADR 0164): its PNG goes to the object store, and its row
        lasts one day. The decode refuses a bad image at once. The upload
        makes no model call: ``POST /workspace/readings/{reading_id}/read``
        starts the reading."""
        return await held_upload(request, _form_image_answer)

    async def _form_image_answer(
        owner: str, upload: _ImageUpload, data: bytes, current: Current
    ) -> Response:
        limit = current.answers.limits.max_sources
        added = await readings.add_form_image(owner, upload.name, data, limit=limit)
        match added:
            case DirectImage():
                return JSONResponse(
                    {"id": added.id, "state": "unread"}, status_code=201
                )
            case ReadingRefusal():
                return _refused(added)
            case "over_limit":
                return json_message(429, FORM_READINGS_FULL)

    @app.get("/workspace/readings/{reading_id}")
    async def form_reading(reading_id: str, request: Request) -> Response:
        """The state of a direct upload of the form: ``unread``, ``reading``,
        ``failed`` with its message, or the reading row."""
        status = await readings.direct_status(reading_id, granted_owner(request))
        return _direct_answer(reading_id, status)

    async def start_direct_reading(
        reading_id: str, request: Request, kind: StartKind
    ) -> Response:
        """Start the reading of a direct upload where the start rule reads
        from its state. The answer is the state, at once (202) where the
        reading starts."""
        owner = granted_owner(request)
        status = await readings.direct_status(reading_id, owner)
        if not isinstance(status, ImageStatus):
            return _direct_answer(reading_id, status)
        if isinstance(off := image_settings(cell.read()), ReadingRefusal):
            return _refused(off)
        if not await readings.start_direct(reading_id, owner, kind):
            status = await readings.direct_status(reading_id, owner)
            return _direct_answer(reading_id, status)
        return _direct_answer(reading_id, ImageStatus("reading", None), 202)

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
        if not await readings.holds_direct(reading_id, granted_owner(request)):
            return json_message(404, MISSING_DIAGRAM)
        return await edit(reading_id, None, request, MISSING_DIAGRAM)

    @app.post("/workspace/readings/{reading_id}/confirm")
    async def confirm_form_reading(reading_id: str, request: Request) -> Response:
        """Confirm the edited reading of a direct upload. A confirmed reading
        takes a second confirm."""
        if not await readings.holds_direct(reading_id, granted_owner(request)):
            return json_message(404, MISSING_DIAGRAM)
        return await confirm(reading_id, None, request, MISSING_DIAGRAM)

    @app.delete("/workspace/readings/{reading_id}")
    async def remove_form_reading(reading_id: str, request: Request) -> Response:
        """Remove a direct upload of the form at once (ADR 0164). A reading
        of an Owner File stays."""
        if not await readings.remove_direct(reading_id, granted_owner(request)):
            return json_message(404, MISSING_DIAGRAM)
        return Response(status_code=204)


def _icon(shapes: str) -> str:
    """An icon of an upload menu: the stroke of ``shapes``, 20 px square, in
    the accent colour that the menu style gives it. Static markup, so it
    takes no escape."""
    return (
        '<svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20"'
        ' fill="none" stroke="currentColor" stroke-width="1.8"'
        f' stroke-linecap="round" stroke-linejoin="round">{shapes}</svg>'
    )


#: The name and the icon of the upload item of each format, in the upload
#: menu of the Files page and of the analysis form. The item of a format of
#: :data:`~katra.sources.FORMATS` gives its extensions as its hint, and the
#: image item gives :data:`~katra.images.DECODER_FORMAT_WORDS`.
UPLOAD_ITEMS: dict[FileFormat, tuple[str, str]] = {
    "text/plain": (
        "Transcript",
        _icon(
            '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/>'
            '<path d="M14 3v6h6M8 13h8M8 17h5"/>'
        ),
    ),
    "text/vnd.mermaid": (
        "Mermaid diagram",
        _icon(
            '<rect x="3" y="3" width="6" height="6" rx="1"/>'
            '<rect x="15" y="15" width="6" height="6" rx="1"/>'
            '<path d="M9 6h4a2 2 0 0 1 2 2v7"/>'
        ),
    ),
    IMAGE_FORMAT: (
        "Diagram image",
        _icon(
            '<rect x="3" y="4" width="18" height="16" rx="2"/>'
            '<circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>'
        ),
    ),
}


def _or_words(words: Sequence[str]) -> str:
    """``words`` as one phrase: "a", "a or b", or "a, b or c"."""
    *first, last = words
    return f"{', '.join(first)} or {last}" if first else last


def _menu_item(attributes: str, icon: str, name: str, hint: str) -> str:
    """An item of an upload menu with the markup ``attributes``: ``icon``,
    ``name``, and ``hint`` below the name."""
    return (
        f'<button type="button" role="menuitem" {attributes}>{icon}'
        f"<span><span>{escape(name)}</span>"
        f'<span class="menu-hint">{escape(hint)}</span></span></button>'
    )


def _upload_item(file_format: FileFormat, accept: Sequence[str], hint: str) -> str:
    """The menu item that opens the file chooser for the files of
    ``file_format``. The page script gives the file input the extensions
    ``accept``."""
    name, icon = UPLOAD_ITEMS[file_format]
    attributes = (
        f'data-format="{escape(file_format)}" data-accept="{escape(",".join(accept))}"'
    )
    return _menu_item(attributes, icon, name, hint)


#: The item of the upload menu of the analysis form that opens the files of
#: Files.
SELECT_FROM_FILES = _menu_item(
    'id="upload-files"',
    _icon(
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2'
        ' 2 0 0 1-2-2z"/>'
    ),
    "Select from Files",
    "Your saved files",
)


def upload_items(current: Current) -> str:
    """The upload items of the upload menu of the Files page and of the
    analysis form: one for each format of :data:`~katra.sources.FORMATS`, and
    the image item where the service reads images. The page finds the
    format of each chosen file from its extension, not from the item."""
    items = [
        _upload_item(name, row.extensions, _or_words(row.extensions))
        for name, row in FORMATS.items()
    ]
    if not isinstance(current.images, ImagesOff):
        items.append(_upload_item(IMAGE_FORMAT, IMAGE_EXTENSIONS, DECODER_FORMAT_WORDS))
    return "".join(items)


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
