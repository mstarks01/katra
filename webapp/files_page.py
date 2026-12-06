"""The Files page of the web app and its JSON routes: the Owner Files of the
caller's account (ADR 0118)."""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict

from katra.authorization import granted_owner
from katra.emoji import without_emoji
from katra.errors import refusal_text
from katra.jobs import WorkStore
from katra.owner_files import (
    NO_TEXT,
    NOT_PLAIN_TEXT,
    NOT_UTF_8,
    OwnerFile,
    name_in_use,
    over_limit,
    too_large,
    upload_refusal,
)
from katra.sources import (
    MAX_LABEL_CHARS,
    SourceFormat,
    SourceKind,
)
from webapp.cell import Cell
from webapp.login import shown
from webapp.page import (
    SIDEBAR,
    THEME_SCRIPT,
    WORKSPACE_STYLE,
    Grants,
    client_scripts,
    fields_refusal,
    json_message,
    model_body,
    render,
    response,
    script_json,
)
from webapp.uploads import (
    PAGE_SOURCE_LABELS,
    SOURCE_FORMATS,
    UPLOAD_ACCEPT,
    FileRefusal,
)

_RESERVED_NAMES = frozenset(PAGE_SOURCE_LABELS.values())


class _FileUpload(BaseModel):
    """The body of ``POST /workspace/files``: an upload to Files.

    The browser reads the file and sends its text, so no route takes a file.
    :func:`~katra.owner_files.upload_refusal` checks the content.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    kind: SourceKind
    format: SourceFormat
    text: str


def _file_view(file: OwnerFile) -> dict[str, object]:
    """What the pages show of an Owner File: no owner ID and no text."""
    return {
        "id": file.id,
        "name": file.name,
        "kind": file.kind,
        "format": file.format,
        "size_bytes": file.size_bytes,
        "created_at": file.created_at.isoformat(),
    }


#: The answer to a delete of a file that the caller's account does not hold.
_NO_SUCH_FILE = "This file is no longer in Files."


class FilesLimits(TypedDict):
    """The limits that ``files.js`` reads."""

    max_owner_files: int
    max_bytes: int
    name_chars: int


def file_refusals(max_bytes: int, max_files: int) -> dict[FileRefusal, str]:
    """Each :data:`FileRefusal` in the server's words (:func:`upload_refusal`)."""
    return {
        "too_large": too_large(max_bytes),
        "not_utf_8": NOT_UTF_8,
        "not_plain_text": NOT_PLAIN_TEXT,
        "no_text": NO_TEXT,
        "at_limit": over_limit(max_files),
    }


#: The Files page calls ``/workspace/files`` to list, add and delete files.
_FILES_GRANTS = Grants(script=True, style=True, connect=True)


_FILES_PAGE = (Path(__file__).parent / "files.html").read_text(encoding="utf-8")


def add_file_routes(app: FastAPI, cell: Cell, store: WorkStore) -> None:
    """Add the Files page and its JSON routes to ``app``. A route that needs
    the Deployment reads it from ``cell``. The list and the delete read only
    ``store``, so they answer while the cell is empty."""

    @app.get("/files", response_class=HTMLResponse)
    async def files_page(request: Request) -> Response:
        """The Files section: the Owner Files of the caller's account (ADR 0118)."""
        current = cell.read()
        limits: FilesLimits = {
            "max_owner_files": current.max_owner_files,
            "max_bytes": current.answers.limits.max_total_bytes,
            "name_chars": MAX_LABEL_CHARS,
        }
        return response(
            shown(
                render(
                    _FILES_PAGE,
                    _FILES_GRANTS,
                    script=client_scripts(
                        "sidebar.js", "text_file.js", "service_answer.js", "files.js"
                    ),
                    workspace_style=WORKSPACE_STYLE,
                    sidebar=SIDEBAR,
                    theme=THEME_SCRIPT,
                    source_formats=SOURCE_FORMATS,
                    file_refusals=script_json(
                        file_refusals(limits["max_bytes"], limits["max_owner_files"])
                    ),
                    upload_accept=UPLOAD_ACCEPT,
                    files_limits=script_json(limits),
                ),
                request,
            )
        )

    @app.get("/workspace/files")
    async def workspace_files(request: Request) -> Response:
        """The caller's Owner Files, the newest first, with no text."""
        files = await store.owned_files(granted_owner(request))
        return JSONResponse([_file_view(file) for file in files])

    @app.post("/workspace/files")
    async def upload_file(request: Request) -> Response:
        """Keep an uploaded file in the caller's Files, with each emoji
        removed (:func:`~katra.emoji.without_emoji`). The answer counts the
        emoji in ``removed_emoji``."""
        current = cell.read()
        upload = await model_body(
            request,
            _FileUpload,
            current.body_limit(),
            fields_refusal(
                _FileUpload,
                "Expected a JSON object with a name, a kind, a format and a text.",
                refusal_text,
            ),
        )
        text, removed = await anyio.to_thread.run_sync(without_emoji, upload.text)
        refusal = upload_refusal(
            upload.name,
            upload.kind,
            upload.format,
            text,
            max_bytes=current.answers.limits.max_total_bytes,
            page_labels=_RESERVED_NAMES,
        )
        if refusal is not None:
            return json_message(400, refusal)
        file = OwnerFile.create(
            owner_id=granted_owner(request),
            name=upload.name,
            kind=upload.kind,
            text=text,
        )
        outcome = await store.add_file(file, text, limit=current.max_owner_files)
        match outcome:
            case "added":
                return JSONResponse(
                    _file_view(file) | {"removed_emoji": removed}, status_code=201
                )
            case "name_in_use":
                return json_message(409, name_in_use(upload.name))
            case "over_limit":
                return json_message(409, over_limit(current.max_owner_files))

    @app.delete("/workspace/files/{file_id}")
    async def delete_owner_file(file_id: str, request: Request) -> Response:
        """Delete an Owner File and keep nothing. Each job that used it keeps
        its own copy (ADR 0119)."""
        if not await store.delete_file(file_id, granted_owner(request)):
            return json_message(404, _NO_SUCH_FILE)
        return Response(status_code=204)
