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
import selectors
import struct
import subprocess
import time
from dataclasses import dataclass
from typing import IO, Literal, assert_never, get_args

from katra import sandbox
from katra.deployment import DEFAULT_IMAGE_DECODER_DIR

__all__ = [
    "DECODER",
    "DECODE_TIMEOUT_SECONDS",
    "IMAGE_EXTENSIONS",
    "MAX_IMAGE_BYTES",
    "MAX_SENT_EDGE",
    "TOO_LARGE_FILE",
    "DecodeOutcome",
    "DecodedImage",
    "DecoderCause",
    "ImageDecoderMissing",
    "ImageRefusal",
    "RefusalCause",
    "decode_image",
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
RefusalCause = Literal[DecoderCause, "heic", "timeout"]

#: The major brands of a HEIC or HEIF file, after ``ftyp`` at byte 4.
_HEIC_BRANDS = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"}
    | {b"mif1", b"msf1"}
)

#: The longest edge of a PNG that the decoder writes: ``LONG_EDGE`` in
#: ``image_decoder/src/main.rs``, which a test holds equal. A reading reserves
#: its tokens for an image of this size before the decode.
MAX_SENT_EDGE = 2_576

#: The refusal of a file above :data:`MAX_IMAGE_BYTES`. The Files page shows
#: it too, for a file that it does not send.
TOO_LARGE_FILE = (
    f"The file is larger than {MAX_IMAGE_BYTES / 1_000_000:g} MB, the most that"
    " the service decodes. Export the image at a smaller size, such as"
    f" {MAX_SENT_EDGE:,} px on its long edge, as PNG or JPEG, then upload it"
    " again."
)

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

#: The bytes of one write to the decoder, or of one read from it.
_CHUNK = 65_536

#: The exit code of a refusal of the decoder: ``REFUSED`` in
#: ``image_decoder/src/main.rs``, which a test holds equal.
_REFUSED = 3

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class DecodedImage:
    """The PNG of an image, and its size before and after the shrink.

    ``source_size`` is the width and the height of the source after the EXIF
    rotation, and ``sent_size`` is the size of the PNG. They differ where the
    decoder shrank the image.
    """

    png: bytes
    source_size: tuple[int, int]
    sent_size: tuple[int, int]


@dataclass(frozen=True)
class ImageRefusal:
    """An image that the service does not send, the message for the analyst,
    and its cause."""

    message: str
    cause: RefusalCause


DecodeOutcome = DecodedImage | ImageRefusal


class ImageDecoderMissing(RuntimeError):
    """An install fault: the decoder is not built, or its sandbox cannot
    start."""


_UNDECODABLE = ImageRefusal(
    "The image does not decode. Export it again as PNG or JPEG.", "undecodable"
)


def _is_heic(data: bytes) -> bool:
    """Whether ``data`` starts as a HEIC or HEIF file."""
    return data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS


def decode_image(data: bytes) -> DecodeOutcome:
    """The PNG of the image ``data``, or why the service refuses it.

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
    if not DECODER.is_file():
        raise ImageDecoderMissing(
            f"the image decoder is not built: {DECODER} does not exist;"
            " run: cd image_decoder && cargo build --release --locked"
        )
    try:
        done = _run(sandbox.command("image-decoder", str(DECODER), _budget()), data)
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
    except _OutputTooLarge:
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


class _OutputTooLarge(Exception):
    """The decoder wrote more than :data:`_STDOUT_LIMIT` or
    :data:`_STDERR_LIMIT` lets through."""


def _run(argv: list[str], data: bytes) -> subprocess.CompletedProcess[bytes]:
    """Run ``argv`` with ``data`` on stdin and no variable, and keep its
    output.

    Raises :class:`subprocess.TimeoutExpired` past
    :data:`DECODE_TIMEOUT_SECONDS`, and :class:`_OutputTooLarge` where stdout
    or stderr goes past its limit. Either way the process is killed, so a
    decoder that writes without end cannot fill the memory of the service.
    """
    deadline = time.monotonic() + DECODE_TIMEOUT_SECONDS
    with subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
    ) as child:
        assert child.stdin and child.stdout and child.stderr
        try:
            kept = _exchange(child.stdin, child.stdout, child.stderr, data, deadline)
            returncode = child.wait(max(deadline - time.monotonic(), 0))
        finally:
            if child.poll() is None:
                child.kill()
    return subprocess.CompletedProcess(argv, returncode, *kept)


def _exchange(
    stdin: IO[bytes], stdout: IO[bytes], stderr: IO[bytes], data: bytes, deadline: float
) -> tuple[bytes, bytes]:
    """Write ``data`` to ``stdin`` and read ``stdout`` and ``stderr`` to
    their ends, up to :data:`_STDOUT_LIMIT` and :data:`_STDERR_LIMIT`."""
    out, err = stdout.fileno(), stderr.fileno()
    read = {out: bytearray(), err: bytearray()}
    limits = {out: _STDOUT_LIMIT, err: _STDERR_LIMIT}
    sent = 0
    os.set_blocking(stdin.fileno(), False)
    with selectors.DefaultSelector() as selector:
        selector.register(stdin, selectors.EVENT_WRITE)
        selector.register(stdout, selectors.EVENT_READ)
        selector.register(stderr, selectors.EVENT_READ)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired("image-decoder", DECODE_TIMEOUT_SECONDS)
            for key, _ in selector.select(left):
                if key.fd not in read:
                    try:
                        sent += os.write(key.fd, data[sent : sent + _CHUNK])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        sent = len(data)
                    if sent >= len(data):
                        selector.unregister(stdin)
                        stdin.close()
                    continue
                chunk = os.read(key.fd, _CHUNK)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                read[key.fd] += chunk
                if len(read[key.fd]) > limits[key.fd]:
                    raise _OutputTooLarge
    return bytes(read[out]), bytes(read[err])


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
    stated = png[16:24] if png.startswith(_PNG_SIGNATURE) else b""
    if len(stated) != 8 or struct.unpack(">II", stated) != sent:
        return _UNDECODABLE
    return DecodedImage(png=png, source_size=source, sent_size=sent)


def _size(value: object) -> tuple[int, int]:
    """A width and a height, each a positive integer."""
    match value:
        case [width, height]:
            return _count(width), _count(height)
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
                    "The file is not a PNG, JPEG, WebP, GIF, BMP or TIFF image.",
                    "format",
                )
            case "too_large":
                width, height = _size([found["width"], found["height"]])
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
