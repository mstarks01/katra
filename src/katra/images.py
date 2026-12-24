"""An uploaded diagram image, as the PNG that a model reads (#2589).

The service decodes each image in ``image_decoder/``, a static Rust binary on
the ``image`` crate with the PNG, JPEG, WebP, GIF, BMP and TIFF decoders only.
:func:`decode_image` runs it under the seccomp launcher :mod:`katra.sandbox`
with the row of the decoder in :data:`katra.sandbox.CONFINEMENTS`: the
decoder gets the image on stdin and writes the PNG on stdout, and its filter
lets through only the calls that it makes. So it can open no file, open no
socket, start no process and run no other program. The row also limits its
address space, and the decoder gets that limit as its memory budget.

The decoder refuses an image above its limits of size, pixel count, pixel
data or memory before it decodes the pixels. It keeps the first frame of an
animated GIF, applies the EXIF rotation, and writes a PNG with no metadata.
It shrinks the PNG to its limits of long edge and of bytes, and it refuses an
image whose PNG is still too large at the smallest long edge that it sends.
``image_decoder/src/main.rs`` holds these limits, and its refusal states the
values that the message here shows.

The service refuses a HEIC file by its first bytes, and a file above
:data:`MAX_IMAGE_BYTES`, before the decoder runs.

**Two outcomes, and an install fault that is neither.** An image that the
decoder writes as a PNG is a :class:`DecodedImage`. An image that it refuses,
that does not decode, or that ends the decoder in another way is an
:class:`ImageRefusal` with a message for the analyst. A missing decoder, or a
sandbox that cannot start, raises :class:`ImageDecoderMissing`.
"""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple, assert_never, get_args

from pydantic import BaseModel, ConfigDict, Field

from katra import sandbox, sandbox_runner
from katra.install_paths import DEFAULT_IMAGE_DECODER_DIR

__all__ = [
    "DECODER",
    "DECODER_FORMAT_WORDS",
    "DECODE_TIMEOUT_SECONDS",
    "IMAGE_EXTENSIONS",
    "LARGEST_SENT",
    "MAX_ICON_SIDE",
    "MAX_IMAGE_BYTES",
    "MAX_SENT_EDGE",
    "PNG_SIGNATURE",
    "TOO_LARGE_FILE",
    "DecodeOutcome",
    "DecodedImage",
    "DecoderCause",
    "ImageDecoderMissing",
    "ImageRefusal",
    "ImageRefusalCause",
    "Size",
    "decode_image",
    "png_size",
    "sent_bound",
]

#: The decoder binary that ``cargo build --release`` writes in
#: ``image_decoder/``. ``image_decoder/.cargo/config.toml`` sets the static
#: target.
DECODER = DEFAULT_IMAGE_DECODER_DIR.joinpath(
    "target", "x86_64-unknown-linux-musl", "release", "katra-image-decoder"
)

#: The most bytes of an uploaded image that the decoder gets: 10 MB. The model
#: gets a PNG of at most 2,576 px on its long edge and 3.75 MB, so a larger
#: upload gives the model no more detail. A diagram export is a few MB, and a
#: usual 12-megapixel phone photo is 2 to 6 MB. A full 48-megapixel photo, or
#: an uncompressed TIFF or BMP, gets the refusal that asks for a smaller
#: export. The bound also holds the request body of an upload, and so the
#: memory of the service, to about 14 MB.
MAX_IMAGE_BYTES = 10_000_000


#: The file extensions of an image that a page sends to the decoder: the six
#: formats of the decoder, and HEIC, which the service refuses with the words
#: of :func:`decode_image`.
IMAGE_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
)

#: The names of the six formats of the decoder, as a page and a refusal say
#: them.
DECODER_FORMAT_WORDS = "PNG, JPEG, WebP, GIF, BMP or TIFF"

#: The longest that a decode may take, in seconds, about eight times the
#: slowest decode measured in the sandbox: a 50-megapixel PNG of random
#: pixels.
DECODE_TIMEOUT_SECONDS = 20

#: Why the service refuses an image: a HEIC file, a format that the decoder
#: does not read, a size above the limits, a PNG that stays too large down to
#: the shortest long edge, an image that does not decode, or a decode past
#: :data:`DECODE_TIMEOUT_SECONDS`.
#: The causes of a refusal that the decoder writes.
DecoderCause = Literal["format", "too_large", "too_detailed", "undecodable"]

#: Each cause of a refusal: the causes of the decoder, and the two that the
#: service finds itself.
ImageRefusalCause = Literal[DecoderCause, "heic", "timeout"]

#: The major brands of a HEIC or HEIF file, after ``ftyp`` at byte 4.
_HEIC_BRANDS = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"}
    | {b"mif1", b"msf1"}
)


class Size(BaseModel):
    """The width and height of an image, in pixels."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    width: int = Field(ge=1)
    height: int = Field(ge=1)


#: The longest edge of a PNG that the decoder writes: ``LONG_EDGE`` in
#: ``image_decoder/src/main.rs``, which a test holds equal.
MAX_SENT_EDGE = 2_576

#: The size of the largest PNG that the decoder sends: the bound of a reading
#: whose PNG is not yet decoded.
LARGEST_SENT = Size(width=MAX_SENT_EDGE, height=MAX_SENT_EDGE)

#: The refusal of a file above :data:`MAX_IMAGE_BYTES`. The Files page shows
#: it too, for a file that it does not send.
TOO_LARGE_FILE = (
    f"The file is larger than {MAX_IMAGE_BYTES / 1_000_000:g} MB, the most that"
    " the service decodes. Export the image at a smaller size, such as"
    f" {MAX_SENT_EDGE:,} px on its long edge, as PNG or JPEG, then upload it"
    " again."
)

#: The longest side of a square icon: ``MAX_ICON_SIDE`` in
#: ``image_decoder/src/main.rs``, which a test holds equal.
MAX_ICON_SIDE = 512

#: The most bytes of the JSON line before the PNG. The line of a correct
#: decoder holds four numbers.
_HEADER_LIMIT = 256

#: The largest PNG of the decoder: ``MAX_PNG_BYTES`` in
#: ``image_decoder/src/main.rs``, which a test holds equal.
_MAX_PNG_BYTES = 3_750_000

#: The most bytes that the service reads from the decoder's stdout: the
#: JSON line, its line end and the largest PNG.
_STDOUT_LIMIT = _HEADER_LIMIT + 1 + _MAX_PNG_BYTES

#: The most bytes that the service reads from the decoder's stderr. A correct
#: decoder writes one JSON line there.
_STDERR_LIMIT = 4_096

#: The limits of one decode.
_LIMITS = sandbox_runner.RunLimits(DECODE_TIMEOUT_SECONDS, _STDOUT_LIMIT, _STDERR_LIMIT)

#: The exit code of a refusal of the decoder: ``REFUSED`` in
#: ``image_decoder/src/main.rs``, which a test holds equal.
_REFUSED = 3

#: The first bytes of every PNG.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class DecodedImage:
    """The PNG of an image, and its size before and after the shrink.

    ``source_size`` is the width and the height of the source after the EXIF
    rotation, and ``sent_size`` is the size of the PNG. They differ where the
    decoder shrank the image.
    """

    png: bytes
    source_size: Size
    sent_size: Size


@dataclass(frozen=True)
class ImageRefusal:
    """An image that the service does not send, the message for the analyst,
    and its cause."""

    message: str
    cause: ImageRefusalCause


DecodeOutcome = DecodedImage | ImageRefusal


#: The longest wait for a build of the decoder. A first build can install the
#: pinned Rust release of ``image_decoder/rust-toolchain.toml`` and fetch each
#: locked crate.
BUILD_TIMEOUT_SECONDS = 900


def _cargo() -> str | None:
    """Rustup's cargo in ``$CARGO_HOME/bin``, else the cargo on ``PATH``.

    Rustup's comes first: only it reads ``rust-toolchain.toml``, and a shell
    that has not read rustup's profile line, or that also has a
    distribution's cargo, does not find it on ``PATH``.
    """
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    rustup = home / "bin" / "cargo"
    return str(rustup) if rustup.is_file() else shutil.which("cargo")


def rustup_installed() -> bool:
    """Whether the cargo of :func:`_cargo` is rustup's: rustup puts each
    cargo that it installs beside ``rustup``. A distribution's cargo package
    ignores ``rust-toolchain.toml``, so it lacks the pinned release and the
    musl target."""
    cargo = _cargo()
    return cargo is not None and Path(cargo).with_name("rustup").is_file()


class BuildFault(NamedTuple):
    """Why a build of the decoder failed, and the output of cargo."""

    reason: str
    output: str


#: The fault of :func:`build_decoder` where no cargo is installed.
NO_CARGO = BuildFault("cargo is not installed", "")


def build_decoder() -> BuildFault | None:
    """Build the decoder in ``image_decoder/`` from its locked crates, and
    give why the build failed, or ``None`` where it passed. Cargo builds again
    only what changed, so a build of a decoder that is up to date is quick."""
    cargo = _cargo()
    if cargo is None:
        return NO_CARGO
    try:
        subprocess.run(
            [cargo, "build", "--release", "--locked", "--bin", DECODER.name],
            cwd=DEFAULT_IMAGE_DECODER_DIR,
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        return BuildFault(f"cargo build failed: {_first_error(exc.stderr)}", exc.stderr)
    except subprocess.TimeoutExpired as exc:
        return BuildFault(
            f"cargo build took longer than {BUILD_TIMEOUT_SECONDS} seconds",
            _text(exc.stderr),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return BuildFault(f"cargo build did not run: {exc}", "")
    if DECODER.is_file():
        return None
    return BuildFault(f"cargo build wrote no {DECODER}", "")


def _text(output: str | bytes | None) -> str:
    """The output that a timeout kept: :mod:`subprocess` gives the bytes of
    a run with ``text=True`` too, or ``None`` where it kept none."""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output or ""


def _first_error(stderr: str) -> str:
    """The first ``error`` line of cargo's output, which names the cause; the
    last line only counts the errors. The last line where none starts with
    ``error``."""
    lines = stderr.strip().splitlines()
    errors = [line for line in lines if line.startswith("error")]
    return (errors or lines or ["no output"])[0 if errors else -1]


class ImageDecoderMissing(RuntimeError):
    """An install fault: the decoder is not built, or its sandbox cannot
    start."""


_UNDECODABLE = ImageRefusal(
    "The image does not decode. Export it again as PNG or JPEG.", "undecodable"
)


def _is_heic(data: bytes) -> bool:
    """Whether ``data`` starts as a HEIC or HEIF file."""
    return data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS


def decode_image(data: bytes, *, square: int | None = None) -> DecodeOutcome:
    """The PNG of the image ``data``, or why the service refuses it.

    With ``square``, the PNG is a square of that side in pixels, from 1 to
    :data:`MAX_ICON_SIDE`, that holds the upright image at the largest size
    that fits with its ratio, centred on transparent pixels. Its sent size is
    the square.

    Raises :class:`ImageDecoderMissing` where the decoder is not built or
    where its sandbox cannot start.
    """
    if _is_heic(data):
        return ImageRefusal(
            "HEIC images are not supported. Export the image as JPEG or PNG,"
            " then upload it again.",
            "heic",
        )
    if len(data) > MAX_IMAGE_BYTES:
        return ImageRefusal(TOO_LARGE_FILE, "too_large")
    if square is not None and not 1 <= square <= MAX_ICON_SIDE:
        raise ValueError(f"the side of an icon is 1 to {MAX_ICON_SIDE} px")
    if not DECODER.is_file():
        raise ImageDecoderMissing(
            f"the image decoder is not built: {DECODER} does not exist;"
            " run: cd image_decoder && cargo build --release --locked"
        )
    try:
        done = sandbox_runner.run(
            "image-decoder",
            [str(DECODER), _budget(), *([] if square is None else [str(square)])],
            data,
            _LIMITS,
            env={},
        )
    except OSError as exc:
        raise ImageDecoderMissing(
            f"the image decoder cannot start ({exc.strerror}); check the install"
            " of Python and of the decoder"
        ) from exc
    except subprocess.TimeoutExpired:
        return ImageRefusal(
            f"The image took longer than {DECODE_TIMEOUT_SECONDS} s to decode.",
            "timeout",
        )
    except sandbox_runner.OutputTooLarge:
        return _UNDECODABLE
    if done.returncode == sandbox.FAULT_EXIT:
        raise ImageDecoderMissing(done.stderr.decode(errors="replace").strip())
    if done.returncode == _REFUSED:
        return _refusal(done.stderr)
    if done.returncode == 0:
        return _decoded(done.stdout)
    # A crash, or the end of the memory limit.
    return _UNDECODABLE


def _budget() -> str:
    """The memory budget of the decoder: the limit of the address space in
    the decoder's row of :data:`katra.sandbox.CONFINEMENTS`."""
    budget = sandbox.CONFINEMENTS["image-decoder"].address_space
    if budget is None:
        raise ImageDecoderMissing("the row of the image decoder holds no memory limit")
    return str(budget)


def _decoded(stdout: bytes) -> DecodeOutcome:
    """The PNG and the sizes of the decoder's output: one JSON line, then the
    PNG. An output of another shape is an image that did not decode."""
    header, _, png = stdout.partition(b"\n")
    if len(header) > _HEADER_LIMIT:
        return _UNDECODABLE
    try:
        sizes = json.loads(header)
        source = _size(sizes["source_size"])
        sent = _size(sizes["sent_size"])
    except (ValueError, TypeError, KeyError):
        return _UNDECODABLE
    if png_size(png) != sent:
        return _UNDECODABLE
    return DecodedImage(png=png, source_size=source, sent_size=sent)


def png_size(png: bytes) -> Size | None:
    """The width and the height that the ``IHDR`` chunk of ``png`` states,
    or ``None`` where ``png`` is not a PNG with a positive size."""
    if len(png) < 24 or not png.startswith(PNG_SIGNATURE) or png[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", png[16:24])
    return Size(width=width, height=height) if width and height else None


def sent_bound(png: bytes) -> Size:
    """The largest size that a decode of the stored PNG ``png`` sends: the
    size that its header states, each edge at most :data:`MAX_SENT_EDGE`, or
    :data:`LARGEST_SENT` where ``png`` states no size. The decoder shrinks
    an image and never grows it, so the decode of its own PNG sends that
    size."""
    stated = png_size(png)
    if stated is None:
        return LARGEST_SENT
    return Size(
        width=min(stated.width, MAX_SENT_EDGE),
        height=min(stated.height, MAX_SENT_EDGE),
    )


def _size(value: object) -> Size:
    """A width and a height, each a positive integer."""
    match value:
        case [width, height]:
            return Size(width=_count(width), height=_count(height))
    raise ValueError(f"not a size: {value!r}")


def _count(value: object) -> int:
    """A positive integer of the decoder's JSON. A JSON ``true`` reads as a
    ``bool``, which is an ``int`` too, so the check names it."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValueError(f"not a count: {value!r}")


def _refusal(stderr: bytes) -> ImageRefusal:
    """The refusal that the decoder wrote as one JSON line."""
    try:
        found = json.loads(stderr.strip().splitlines()[-1])
        if found["refused"] not in get_args(DecoderCause):
            raise ValueError(f"not a cause: {found['refused']!r}")
        cause: DecoderCause = found["refused"]
        match cause:
            case "format":
                return ImageRefusal(
                    f"The file is not a {DECODER_FORMAT_WORDS} image.",
                    "format",
                )
            case "too_large":
                width, height = _count(found["width"]), _count(found["height"])
                return ImageRefusal(
                    f"The image is {width:,} × {height:,} px. The limit is"
                    f" {_count(found['max_side']):,} px on a side,"
                    f" {_count(found['max_pixels']) / 1_000_000:g} megapixels and"
                    f" {_count(found['max_bytes']) / 1_000_000:g} MB of pixel data."
                    " The decode must also fit in the"
                    f" {_count(found['max_memory']) // 1024**2:,} MiB of memory of"
                    " the decoder. Send a smaller export, or an export with 8"
                    " bits for each channel.",
                    "too_large",
                )
            case "too_detailed":
                return ImageRefusal(
                    "The image has too much detail: its PNG is still above"
                    f" {_count(found['max_png_bytes']) / 1_000_000:g} MB at a long"
                    f" edge of {_count(found['long_edge']):,} px, the smallest"
                    " that the service sends. Send an export or a cleaner photo.",
                    "too_detailed",
                )
            case "undecodable":
                return _UNDECODABLE
            case _:
                assert_never(cause)
    except (
        IndexError,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        RecursionError,
    ):
        return _UNDECODABLE
