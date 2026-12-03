"""What each page that takes a source file reads: the format table, the
``accept`` attribute of a file field, the keys of a refusal that a page shows
for a file, and the labels of the Sources that the form page makes."""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from katra.sources import ANSWERS_LABEL, FORMATS, SourceKind
from webapp.page import escape, script_json

#: The label of each Source that a job of this app gets beside its Owner
#: Files, by kind: the three that the form page makes, which it reads from
#: here, and the answers Source that the service composes. An upload to Files
#: refuses each one as a name, because a job that held both would repeat a
#: label (#2062).
PAGE_SOURCE_LABELS: dict[SourceKind, str] = {
    "description": "Pasted description",
    "transcript": "Uploaded transcript",
    "diagram": "Uploaded diagram",
    "answers": ANSWERS_LABEL,
}


#: The key of each refusal that ``text_file.js`` and ``files.js`` show for a
#: file they check before the server does. ``at_limit`` is the refusal that a
#: page shows where its list holds the most items it can keep.
FileRefusal = Literal["too_large", "not_utf_8", "not_plain_text", "no_text", "at_limit"]


#: The format table as each page that uploads reads it, and the ``accept``
#: attribute of its file field: both from :data:`FORMATS` (ADR 0120).
SOURCE_FORMATS = script_json({name: asdict(row) for name, row in FORMATS.items()})
UPLOAD_ACCEPT = escape(
    ",".join(extension for row in FORMATS.values() for extension in row.extensions)
)
