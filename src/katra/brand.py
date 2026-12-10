"""The **Brand** of a deployment: the display name and the logo that the app
shows in place of "Katra" (#2722).

The name is the Deployment Setting ``KATRA_BRAND_NAME``: a settings row that
the process environment overrides, as each other setting (ADR 0153). The logo
is the settings row :data:`LOGO_ROW` of the job store. It holds the base64 of
the PNG that the image decoder writes (ADR 0167), never the uploaded bytes,
and the process environment does not set it.

:func:`read_brand` is **the one reader of the two values**. Each build of a
settings revision calls it, and the app holds its :class:`Brand`. Each other
reader of the name or the logo reads that :class:`Brand`.

:func:`name_refusal` and :func:`logo_upload` are the rules that a save of the
Settings page applies.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import struct
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

from katra.images import ImageDecoderMissing, ImageRefusal, decode_image

logger = logging.getLogger(__name__)

#: The Deployment Setting of the display name.
BRAND_NAME_VAR = "KATRA_BRAND_NAME"

#: The key of the settings row that holds the logo. It is not a variable: the
#: process environment cannot hold an image.
LOGO_ROW = "brand.logo"

#: The name that the app shows where no name is set.
DEFAULT_NAME = "Katra"

#: The most characters of a display name.
MAX_NAME_CHARS = 40

#: The punctuation that a display name can hold. Each other character must be
#: a letter, a mark, a digit or a space. The set holds no character of markup:
#: no ``<``, ``>``, ``"``, `````, ``\\``, ``$``, ``{`` or ``}``.
NAME_PUNCTUATION = frozenset(" -_.,:;!?()+/&'@#")

#: The most bytes of an uploaded logo file.
MAX_LOGO_BYTES = 256 * 1024
#: The largest logo on each side, in pixels.
MAX_LOGO_SIDE = 512
#: The shortest logo, in pixels.
MIN_LOGO_HEIGHT = 64

#: The rule of a logo file, which each refusal of an upload states.
LOGO_RULE = (
    "The logo must be a PNG, WebP or JPEG file of at most"
    f" {MAX_LOGO_BYTES // 1024} KB, at most {MAX_LOGO_SIDE} × {MAX_LOGO_SIDE} px,"
    f" and at least {MIN_LOGO_HEIGHT} px tall."
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def env_variables() -> tuple[str, ...]:
    """The variable of the display name. The logo has no variable."""
    return (BRAND_NAME_VAR,)


@dataclass(frozen=True)
class Logo:
    """A stored logo: the PNG of the decoder, its size and the SHA-256 of the
    PNG, as hex."""

    png: bytes
    width: int
    height: int
    digest: str


@dataclass(frozen=True)
class Brand:
    """The display name, and the logo or ``None`` for the default icon."""

    name: str
    logo: Logo | None


#: The brand of a deployment that sets no name and no logo.
DEFAULT_BRAND = Brand(DEFAULT_NAME, None)


def name_refusal(value: str) -> str | None:
    """Why the name rule refuses ``value``, or ``None`` where it passes.

    The rule reads the value with its spaces trimmed. An empty value passes:
    it means :data:`DEFAULT_NAME`. A character outside the closed set of
    letters, marks, digits and :data:`NAME_PUNCTUATION` is refused, so a
    control character, a format character and markup never pass. The reason
    never repeats the value.
    """
    name = value.strip()
    if len(name) > MAX_NAME_CHARS:
        return f"is longer than {MAX_NAME_CHARS} characters"
    if not all(_name_character(char) for char in name):
        return (
            "holds a character other than a letter, a digit, a space or one"
            f" of {''.join(sorted(NAME_PUNCTUATION - {' '}))}"
        )
    return None


def _name_character(char: str) -> bool:
    """Whether a display name can hold ``char``."""
    return char in NAME_PUNCTUATION or unicodedata.category(char)[0] in "LMN"


def logo_upload(data: bytes) -> Logo | str:
    """The logo of the uploaded file ``data``, or the refusal on its row.

    It refuses a file over :data:`MAX_LOGO_BYTES`, and a file whose first
    bytes are not those of a PNG, a WebP or a JPEG file, before the decoder
    runs. The decoder then decodes it in its sandbox and writes a PNG with no
    metadata (:func:`~katra.images.decode_image`). Its size after the EXIF
    rotation must be at most :data:`MAX_LOGO_SIDE` on each side and at least
    :data:`MIN_LOGO_HEIGHT` tall. Each refusal states :data:`LOGO_RULE`.
    """
    if len(data) > MAX_LOGO_BYTES:
        return f"The file is larger than {MAX_LOGO_BYTES // 1024} KB. {LOGO_RULE}"
    if not _logo_format(data):
        return f"The file is not a PNG, WebP or JPEG image. {LOGO_RULE}"
    try:
        outcome = decode_image(data)
    except ImageDecoderMissing as exc:
        logger.error("a logo upload found no image decoder: %s", exc)
        return (
            "The image decoder of this service is not built, so the service"
            " cannot read a logo. Ask the operator to build it."
        )
    if isinstance(outcome, ImageRefusal):
        return f"{outcome.message} {LOGO_RULE}"
    width, height = outcome.source_size
    if width > MAX_LOGO_SIDE or height > MAX_LOGO_SIDE:
        return f"The image is {width} × {height} px. {LOGO_RULE}"
    if height < MIN_LOGO_HEIGHT:
        return f"The image is {height} px tall. {LOGO_RULE}"
    return _logo(outcome.png)


def _logo_format(data: bytes) -> bool:
    """Whether ``data`` starts as a PNG, a JPEG or a WebP file."""
    return data.startswith((_PNG_SIGNATURE, b"\xff\xd8\xff")) or (
        data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    )


def _logo(png: bytes) -> Logo | str:
    """The logo of the decoder's PNG, with the size that its header states."""
    size = _png_size(png)
    if size is None:
        return f"The image does not decode. {LOGO_RULE}"
    width, height = size
    return Logo(png, width, height, hashlib.sha256(png).hexdigest())


def _png_size(png: bytes) -> tuple[int, int] | None:
    """The width and the height of the ``IHDR`` chunk of ``png``, or ``None``
    where ``png`` is not a PNG with a positive size."""
    if not png.startswith(_PNG_SIGNATURE) or png[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", png[16:24])
    return (width, height) if width and height else None


def logo_row(logo: Logo) -> str:
    """The value of :data:`LOGO_ROW` that holds ``logo``."""
    return base64.b64encode(logo.png).decode("ascii")


def read_brand(env: Mapping[str, str], logo: str | None) -> Brand:
    """The brand of the settings ``env`` and of the stored logo row ``logo``.

    **The one reader of the brand.** The name is the trimmed value of
    :data:`BRAND_NAME_VAR`, or :data:`DEFAULT_NAME` where it is unset, empty
    or refused by :func:`name_refusal`. The logo is the PNG of the row, or
    ``None`` where no row is stored or the row does not hold a PNG. A refused
    name and an unreadable row each write an error line that never repeats
    the value.
    """
    name = env.get(BRAND_NAME_VAR, "").strip()
    if name_refusal(name) is not None:
        logger.error(
            "%s fails the name rule, so the app shows %s", BRAND_NAME_VAR, DEFAULT_NAME
        )
        name = ""
    return Brand(name or DEFAULT_NAME, None if logo is None else _stored_logo(logo))


def _stored_logo(row: str) -> Logo | None:
    """The logo of a stored row, or ``None`` where it holds no PNG."""
    try:
        found = _logo(base64.b64decode(row, validate=True))
    except (binascii.Error, ValueError):
        found = "not base64"
    if isinstance(found, str):
        logger.error("the stored %s holds no PNG, so the app shows no logo", LOGO_ROW)
        return None
    return found
