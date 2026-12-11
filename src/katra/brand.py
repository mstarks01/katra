"""The **Brand** of a deployment: the display name and the logo that the app
shows in place of "Katra" (#2722).

The name is the Deployment Setting ``KATRA_BRAND_NAME``: a settings row that
the process environment overrides, as each other setting (ADR 0153). The logo
is the settings row :data:`LOGO_ROW` of the job store. It holds the base64 of
the PNG that the image decoder writes (ADR 0167), never the uploaded bytes,
and the process environment does not set it.

:func:`read_brand` is **the one reader of the two values**: it reads the name
through :func:`_stated_name` and the logo through :func:`read_logo`. Each build
of a settings revision calls it, and the app holds its :class:`Brand`. Each other
reader of the name or the logo reads that :class:`Brand`. The writer of each
Audit Record is the one exception. It reads the name in its own transaction
through :func:`brand_name`, the rule of the name that :func:`read_brand`
applies.

:func:`name_refusal` and :func:`logo_upload` are the rules that a save of the
Settings page applies. :func:`logo_icon` makes the tab icons of a logo.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import logging
import struct
import threading
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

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
#: a letter, a mark or a digit. The set holds no ``<``, ``>``, ``"`` or ``&``,
#: so no tag, no double-quoted attribute and no character reference can form,
#: and no `````, ``\\``, ``$``, ``{`` or ``}``. Each page escapes the name for
#: its own context.
NAME_PUNCTUATION = frozenset(" -_.,:;!?()+/'@#")

#: The letters and the marks that draw nothing: the Hangul fillers, the
#: combining grapheme joiner, the Khmer inherent vowels, the Mongolian
#: variation selectors and the variation selectors. A name never holds one.
INVISIBLE = frozenset(
    {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFFA0}
    | set(range(0x180B, 0x1810))
    | set(range(0xFE00, 0xFE10))
    | set(range(0xE0100, 0xE01F0))
)

#: The most marks after one letter or digit.
MAX_MARKS = 2

#: The most bytes of an uploaded logo file.
MAX_LOGO_BYTES = 256 * 1024
#: The largest logo on each side, in pixels.
MAX_LOGO_SIDE = 512
#: The shortest logo, in pixels.
MIN_LOGO_HEIGHT = 64

#: The ``rel`` of the page link to each tab icon, by the side of the icon in
#: pixels: the icon of a browser tab and the icon of a phone's home screen.
ICON_RELS = {32: "icon", 180: "apple-touch-icon"}

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: Each format of a logo file.
LogoFormat = Literal["png", "webp", "jpeg"]


@dataclass(frozen=True)
class LogoFormatRow:
    """One format of a logo file: its name in the rule, its media type, and
    the test of its first bytes."""

    name: str
    media_type: str
    starts: Callable[[bytes], bool]


#: The formats of a logo file, in the order of the rule.
LOGO_FORMATS: dict[LogoFormat, LogoFormatRow] = {
    "png": LogoFormatRow(
        "PNG", "image/png", lambda data: data.startswith(_PNG_SIGNATURE)
    ),
    "webp": LogoFormatRow(
        "WebP", "image/webp", lambda data: data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    ),
    "jpeg": LogoFormatRow(
        "JPEG", "image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")
    ),
}

*_FIRST, _LAST = (row.name for row in LOGO_FORMATS.values())
#: The names of the formats as the rule says them: "PNG, WebP or JPEG".
_FORMAT_NAMES = f"{', '.join(_FIRST)} or {_LAST}"

#: The rule of a logo file, which each refusal of an upload states.
LOGO_RULE = (
    f"The logo must be a {_FORMAT_NAMES} file of at"
    f" most {MAX_LOGO_BYTES // 1024} KB, at most {MAX_LOGO_SIDE} × {MAX_LOGO_SIDE}"
    f" px, and at least {MIN_LOGO_HEIGHT} px tall."
)

#: The refusal of a file over :data:`MAX_LOGO_BYTES`. The page shows it too,
#: for a file that it does not send.
TOO_LARGE_LOGO = f"The file is larger than {MAX_LOGO_BYTES // 1024} KB. {LOGO_RULE}"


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
    letters, marks, digits and :data:`NAME_PUNCTUATION` is refused, and so is
    each character of :data:`INVISIBLE`. So a control character, a format
    character, a character that draws nothing, and ``<``, ``>``, ``"`` and
    ``&`` never pass. A mark must follow a letter or a digit, with at most
    :data:`MAX_MARKS` after each one, and a name that is not empty holds a
    letter or a digit. The reason never repeats the value.
    """
    name = value.strip()
    if len(name) > MAX_NAME_CHARS:
        return f"is longer than {MAX_NAME_CHARS} characters"
    if not all(_name_character(char) for char in name):
        return (
            "holds a character other than a letter, a mark, a digit, a space or"
            f" one of {''.join(sorted(NAME_PUNCTUATION - {' '}))}"
        )
    if not _marks_follow_letters(name):
        return (
            f"holds a mark that does not follow a letter or a digit, or more"
            f" than {MAX_MARKS} marks after one"
        )
    if name and not any(_kind(char) in "LN" for char in name):
        return "holds no letter and no digit"
    return None


def _kind(char: str) -> str:
    """The major Unicode category of ``char``, such as ``L`` for a letter."""
    return unicodedata.category(char)[0]


def _name_character(char: str) -> bool:
    """Whether a display name can hold ``char``."""
    if ord(char) in INVISIBLE:
        return False
    return char in NAME_PUNCTUATION or _kind(char) in "LMN"


def _marks_follow_letters(name: str) -> bool:
    """Whether each mark of ``name`` follows a letter or a digit, with at
    most :data:`MAX_MARKS` marks after each one."""
    run = MAX_MARKS + 1
    for char in name:
        if _kind(char) != "M":
            run = 0 if _kind(char) in "LN" else MAX_MARKS + 1
        elif (run := run + 1) > MAX_MARKS:
            return False
    return True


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
        return TOO_LARGE_LOGO
    if not any(row.starts(data) for row in LOGO_FORMATS.values()):
        return f"The file is not a {_FORMAT_NAMES} image. {LOGO_RULE}"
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


def logo_value(logo: Logo) -> str:
    """The value of :data:`LOGO_ROW` that holds ``logo``."""
    return base64.b64encode(logo.png).decode("ascii")


def read_brand(env: Mapping[str, str], logo: str | None) -> Brand:
    """The brand of the settings ``env`` and of the stored logo row ``logo``.

    **The one reader of the brand**, through :func:`_stated_name` and
    :func:`read_logo`. The name is the trimmed value of
    :data:`BRAND_NAME_VAR`, or :data:`DEFAULT_NAME` where it is unset, empty
    or refused by :func:`name_refusal`. The logo is the PNG of the row, or
    ``None`` where no row is stored or the row does not hold a PNG. A refused
    name and an unreadable row each write an error line that never repeats
    the value.
    """
    name, refused = _stated_name(env)
    if refused:
        logger.error(
            "%s fails the name rule, so the app shows %s", BRAND_NAME_VAR, DEFAULT_NAME
        )
    return Brand(name, read_logo(logo))


def brand_name(env: Mapping[str, str]) -> str:
    """The display name of the settings ``env``, by the rule of
    :func:`read_brand`. It writes no line, so the writer of each Audit Record
    reads it; :func:`read_brand` writes the error line of a refused name."""
    return _stated_name(env)[0]


def _stated_name(env: Mapping[str, str]) -> tuple[str, bool]:
    """The display name of the settings ``env``, and whether the name rule
    refused the stated value. The name is the trimmed value of
    :data:`BRAND_NAME_VAR`, or :data:`DEFAULT_NAME` where it is unset, empty
    or refused by :func:`name_refusal`."""
    name = env.get(BRAND_NAME_VAR, "").strip()
    if name_refusal(name) is not None:
        return DEFAULT_NAME, True
    return name or DEFAULT_NAME, False


def read_logo(row: str | None) -> Logo | None:
    """The logo of the stored row ``row``, or ``None`` where no row is stored
    or the row holds no PNG. :func:`read_brand` reads the logo here, and so
    does the Settings page, which needs no name."""
    if row is None:
        return None
    try:
        found = _logo(base64.b64decode(row, validate=True))
    except (binascii.Error, ValueError):
        found = "not base64"
    if isinstance(found, str):
        logger.error("the stored %s holds no PNG, so the app shows no logo", LOGO_ROW)
        return None
    return found


def logo_icon(logo: Logo, side: int) -> bytes | None:
    """The PNG of the tab icon of ``side`` pixels of ``logo``: the logo
    centred in a transparent square. ``None`` where the decoder refuses the
    logo or cannot start, with an error line.

    The image decoder makes the icon in its sandbox
    (:func:`~katra.images.decode_image`). The stored logo is a PNG that the
    decoder wrote, but the service does not trust the store to hold only
    that: a changed row reaches only the sandbox. The process keeps the icon
    of each side of the current logo, also where it is ``None``, so the
    decoder runs once for each logo and side, not for each request. A lock
    holds the requests that come before the first icon, so they start no
    second decode.
    """
    with _ICON_LOCK:
        return _icon(logo, side)


_ICON_LOCK = threading.Lock()


@functools.lru_cache(maxsize=len(ICON_RELS))
def _icon(logo: Logo, side: int) -> bytes | None:
    """The icon of :func:`logo_icon`."""
    try:
        outcome = decode_image(logo.png, square=side)
    except ImageDecoderMissing as exc:
        logger.error("a tab icon of the logo found no image decoder: %s", exc)
        return None
    if isinstance(outcome, ImageRefusal):
        logger.error(
            "the image decoder refused the stored %s (%s), so the app shows no"
            " tab icon",
            LOGO_ROW,
            outcome.cause,
        )
        return None
    return outcome.png
