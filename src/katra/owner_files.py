"""Owner Files: the supporting files an **Owner** keeps in the web app's Files
section, for use in any analysis of that owner (ADR 0118).

The text of an Owner File is an object under
:func:`~katra.objects.file_key`, and one row names it. The row holds
what a page lists and what a job copies: the name, the kind, the SHA-256 of
the object, its size and the time of the upload. A text file's kind gives its
format. A job copies the text as a :class:`~katra.sources.Source`, so a
delete of the Owner File changes no job (ADR 0119).

An image Owner File holds the PNG that the decoder wrote from a diagram
image, never the upload itself. Its kind is ``diagram`` and its format is
:data:`IMAGE_FORMAT`. A job takes its confirmed **Reading**, never its
object (ADR 0164).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from datetime import UTC, datetime
from typing import Literal, Self
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from katra.characters import REFUSED_CHARACTER_KINDS, plain_name
from katra.parsing import Sha256Hex
from katra.readings import Size
from katra.sources import (
    DIAGRAM_TYPES,
    FORMATS,
    KIND_FORMATS,
    MAX_LABEL_CHARS,
    OWNER_FILE_ID,
    Source,
    SourceFormat,
    SourceKind,
    as_label,
    is_read_diagram_type,
    text_digest,
)

OWNER_FILE_ID_PATTERN = re.compile(OWNER_FILE_ID)

#: The format of an image Owner File: the PNG that the decoder writes.
ImageFormat = Literal["image/png"]
IMAGE_FORMAT: ImageFormat = "image/png"
#: What an Owner File is written in: a text format of the upload table, or
#: the PNG of an image.
FileFormat = Literal[SourceFormat, ImageFormat]

#: How a page names each format of an Owner File: the label of each row of
#: :data:`FORMATS`, and the image.
FORMAT_LABELS: dict[FileFormat, str] = {
    **{name: row.label for name, row in FORMATS.items()},
    IMAGE_FORMAT: "PNG image",
}

#: What one :meth:`~katra.jobs.WorkStore.add_file` call did.
#: ``name_in_use`` and ``over_limit`` refuse the upload.
FileAdmission = Literal["added", "name_in_use", "over_limit"]


class OwnerFile(BaseModel):
    """The row of one Owner File: everything but its text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=OWNER_FILE_ID)
    owner_id: str
    #: The Source label that a job gives the copy, so it obeys the label rule.
    name: str = Field(min_length=1, max_length=MAX_LABEL_CHARS)
    kind: SourceKind
    format: FileFormat
    #: The width and the height of an image's upload, before the decoder
    #: shrank it: the size that a "read again" of the image reports. A text
    #: file holds neither.
    source_width: int | None = Field(ge=1)
    source_height: int | None = Field(ge=1)
    sha256: Sha256Hex
    size_bytes: int = Field(ge=0)
    created_at: datetime

    @field_validator("name")
    @classmethod
    def _plain_name(cls, value: str) -> str:
        return plain_name(value)

    @field_validator("kind")
    @classmethod
    def _uploaded_kind(cls, value: SourceKind) -> SourceKind:
        if value not in KIND_FORMATS:
            raise ValueError(f"no upload format allows the {value} kind")
        return value

    @model_validator(mode="after")
    def _format_of_the_kind(self) -> Self:
        # A text file's kind gives its format, and an image is a diagram.
        held = (
            self.kind == "diagram"
            if self.is_image
            else KIND_FORMATS[self.kind] == self.format
        )
        if not held:
            raise ValueError(f"a {self.kind} file is not {self.format}")
        sized = (self.source_width is not None, self.source_height is not None)
        if sized != (self.is_image, self.is_image):
            raise ValueError(
                "an image file holds the size of its upload; a text file holds none"
            )
        return self

    @property
    def source_size(self) -> Size | None:
        """The width and the height of an image's upload, or ``None`` for a
        text file."""
        if self.source_width is None or self.source_height is None:
            return None
        return Size(width=self.source_width, height=self.source_height)

    @property
    def is_image(self) -> bool:
        """Whether the file holds the PNG of a diagram image."""
        return self.format == IMAGE_FORMAT

    @classmethod
    def create(
        cls,
        *,
        owner_id: str,
        name: str,
        kind: SourceKind,
        text: str,
    ) -> Self:
        """The row of a new upload of ``text``, with a new ID."""
        return cls(
            id=f"file-{uuid4().hex}",
            owner_id=owner_id,
            name=name,
            kind=kind,
            # The kind's own check refuses a kind that no format allows.
            format=KIND_FORMATS.get(kind, "text/plain"),
            source_width=None,
            source_height=None,
            sha256=text_digest(text),
            size_bytes=len(text.encode("utf-8")),
            created_at=datetime.now(UTC),
        )

    @classmethod
    def create_image(
        cls, *, owner_id: str, name: str, png: bytes, source_size: Size
    ) -> Self:
        """The row of a new image upload whose decoded PNG is ``png``, with a
        new ID. ``source_size`` is the size of the upload before the shrink.
        The store checks the digest against its own rule,
        :func:`~katra.jobs.object_digest`, which this module cannot import."""
        return cls(
            id=f"file-{uuid4().hex}",
            owner_id=owner_id,
            name=name,
            kind="diagram",
            format=IMAGE_FORMAT,
            source_width=source_size.width,
            source_height=source_size.height,
            sha256=hashlib.sha256(png).hexdigest(),
            size_bytes=len(png),
            created_at=datetime.now(UTC),
        )


#: A character that a plain text file does not hold: each C0 and C1 control
#: character but a tab, a line feed and a carriage return. The page holds the
#: same class in ``webapp/static/text_file.js``, and a test runs both.
CONTROL_CHARACTER = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

_QUOTED = [f"“{name}”" for name in DIAGRAM_TYPES]
_TYPES = ", ".join(_QUOTED[:-1]) + " or " + _QUOTED[-1]


def name_in_use(name: str) -> str:
    """The refusal of a name that the owner already gives another file."""
    return f"You already have a file named “{name}”. Give this file a different name."


def too_large(max_bytes: int) -> str:
    """The refusal of a file over the byte limit of one analysis."""
    return (
        f"This file is larger than the {max_bytes:,} bytes that one analysis can carry."
    )


#: The refusal of a file that is not strict UTF-8. The page decodes a file and
#: shows it, and :func:`text_refusal` shows it for a text that holds a lone
#: surrogate.
NOT_UTF_8 = "The page could not read this file as UTF-8 text. Upload a plain text file."

#: The refusal of a file that holds a control character.
NOT_PLAIN_TEXT = "This file holds control characters, so it is not a plain text file."

#: The refusal of a file that holds no text.
NO_TEXT = "This file holds no text."

#: The answer to a request for a file that the owner does not hold.
FILE_GONE = "This file is no longer in Files."


def over_limit(limit: int) -> str:
    """The refusal of an upload over the owner's count limit."""
    return (
        f"Files holds {limit} files, the most it can keep. Delete a file before"
        " you add another."
    )


def text_refusal(text: str, *, max_bytes: int, too_large: str) -> str | None:
    """Why ``text`` is not a plain text file of at most ``max_bytes``, or
    ``None``.

    **The one rule of an uploaded text**, for an Owner File and for an
    evidence file of a Control. The checks run in the page's order: strict
    UTF-8, the size, no control character, then some text. ``too_large`` is
    the refusal of a text over the size.
    """
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        return NOT_UTF_8
    if len(data) > max_bytes:
        return too_large
    if CONTROL_CHARACTER.search(text):
        return NOT_PLAIN_TEXT
    if not text.strip():
        return NO_TEXT
    return None


def text_lines(text: str) -> list[str]:
    """Each line of an uploaded ``text``, in order, so that line 1 is the
    first item.

    A text that passes :func:`text_refusal` ends its lines with ``"\\n"``,
    ``"\\r\\n"``, ``"\\r"``, U+2028 or U+2029. ``str.splitlines`` splits on
    each of them, as an editor does, so a line number here is the number a
    person sees. A lint refuses a split on ``"\\n"`` alone
    (``tests/test_one_reader_lints.py``).
    """
    return text.splitlines()


def upload_refusal(
    name: str,
    kind: SourceKind,
    format: SourceFormat,
    text: str,
    *,
    max_bytes: int,
    page_labels: Collection[str],
) -> str | None:
    """Why an upload to Files is refused, or ``None`` where it passes.

    **The one rule of an upload's content.** The checks run in the page's
    order: the kind the format's row allows, the text (:func:`text_refusal`),
    the name and the diagram type. A name in ``page_labels`` is refused, because a job
    that also holds the page's own Source of that label would repeat it. The
    name and the text then pass the :class:`~katra.sources.Source`
    rules, because a job copies the file as a Source with the name as its
    label. Only the store can refuse a name in use or a count over the limit.
    """
    row = FORMATS[format]
    if kind not in row.kinds:
        return f"A {row.label} file cannot be a {kind}."
    refusal = text_refusal(text, max_bytes=max_bytes, too_large=too_large(max_bytes))
    if refusal is not None:
        return refusal
    if name in page_labels:
        return _reserved_name(name)
    if kind == "diagram" and not is_read_diagram_type(text):
        return (
            "This Mermaid file is not a diagram type that the service reads."
            f" Its first diagram line must start with {_TYPES}."
        )
    try:
        Source(kind=kind, label=name, text=text)
    except ValidationError:
        return NAME_RULE
    return None


def _reserved_name(name: str) -> str:
    """The refusal of a name that the page gives one of its own Sources."""
    return (
        f"The page uses the name “{name}” for its own sources. Give this file a"
        " different name."
    )


#: The refusal of a name that a Source refuses as a label.
NAME_RULE = (
    f"Give the file a name of at most {MAX_LABEL_CHARS} characters, on one"
    f" line, with no {REFUSED_CHARACTER_KINDS} characters."
)


def image_name_refusal(name: str, *, page_labels: Collection[str]) -> str | None:
    """Why the name of an image upload to Files is refused, or ``None``: the
    name rules of :func:`upload_refusal`, for a file whose job Source is the
    ``diagram`` Source of its confirmed reading."""
    if name in page_labels:
        return _reserved_name(name)
    try:
        as_label(name)
    except ValidationError:
        return NAME_RULE
    return None
