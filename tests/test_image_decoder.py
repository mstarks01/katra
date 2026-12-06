"""The image decoder in its sandbox (#2589).

Each test image comes from ``test_images``, a test binary of the decoder's
crate that writes an image with the ``image`` crate's encoders, or from the
PNG writer below. ``cargo build --release --locked --manifest-path
image_decoder/Cargo.toml`` builds the decoder and the two test binaries.
"""

from __future__ import annotations

import json
import socket
import struct
import subprocess
import sys
import zlib

import pytest

from katra import images, sandbox
from katra.images import DecodedImage, ImageDecoderMissing, ImageRefusal, decode_image

#: The test binaries beside the decoder.
_TEST_IMAGES = images.DECODER.with_name("test_images")
_PROBE = images.DECODER.with_name("sandbox_probe")

_RED = (255, 0, 0)
_BLUE = (0, 0, 255)


def _made(fmt: str, width: int, height: int, pattern: str = "halves") -> bytes:
    """An image from ``test_images``: ``halves`` has a red left half and a
    blue right half, ``noise`` has random RGBA pixels, and ``frames`` is a
    GIF of a red frame, then a blue frame."""
    return subprocess.run(
        [_TEST_IMAGES, fmt, str(width), str(height), pattern],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout


def _chunk(kind: bytes, body: bytes) -> bytes:
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body))
    )


def _png(width: int, height: int, *extra: bytes, rows: int | None = None) -> bytes:
    """A white RGB PNG with the chunks ``extra`` before its pixel data.
    ``rows`` limits the pixel data to that many rows."""
    raw = (b"\x00" + b"\xff" * 3 * width) * (height if rows is None else rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + b"".join(extra)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    """Each chunk of ``png``: its type and its data."""
    found, at = [], 8
    while at < len(png):
        (length,) = struct.unpack(">I", png[at : at + 4])
        found.append((png[at + 4 : at + 8], png[at + 8 : at + 8 + length]))
        at += 12 + length
    return found


def _pixel(png: bytes, x: int, y: int) -> tuple[int, int, int]:
    """The RGB colour at ``x``, ``y`` of an 8-bit RGB or RGBA PNG."""
    chunks = _chunks(png)
    width, _, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
    assert depth == 8
    step = {2: 3, 6: 4}[colour]
    raw = zlib.decompress(b"".join(data for kind, data in chunks if kind == b"IDAT"))
    stride = width * step
    previous = bytearray(stride)
    for row in range(y + 1):
        line = raw[row * (stride + 1) : (row + 1) * (stride + 1)]
        kind, line = line[0], bytearray(line[1:])
        for i in range(stride):
            left = line[i - step] if i >= step else 0
            up = previous[i]
            corner = previous[i - step] if i >= step else 0
            if kind == 1:
                line[i] = (line[i] + left) % 256
            elif kind == 2:
                line[i] = (line[i] + up) % 256
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) % 256
            elif kind == 4:
                guess = left + up - corner
                near = min(
                    (abs(guess - left), 0, left),
                    (abs(guess - up), 1, up),
                    (abs(guess - corner), 2, corner),
                )
                line[i] = (line[i] + near[2]) % 256
        previous = line
    red, green, blue = previous[x * step : x * step + 3]
    return red, green, blue


def _near(colour: tuple[int, int, int], expected: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= 40 for a, b in zip(colour, expected, strict=True))


def _decoded(data: bytes) -> DecodedImage:
    reading = decode_image(data)
    assert isinstance(reading, DecodedImage), reading
    return reading


def _refused(data: bytes) -> ImageRefusal:
    reading = decode_image(data)
    assert isinstance(reading, ImageRefusal), reading
    return reading


@pytest.mark.parametrize("fmt", ["png", "jpeg", "webp", "gif", "bmp", "tiff"])
def test_each_of_the_six_formats_becomes_a_png(fmt):
    """An image of each format reaches the PNG with its size and its
    colours."""
    reading = _decoded(_made(fmt, 40, 20))

    assert reading.source_size == reading.sent_size == (40, 20)
    assert reading.png.startswith(b"\x89PNG\r\n\x1a\n")
    assert _near(_pixel(reading.png, 2, 10), _RED)
    assert _near(_pixel(reading.png, 37, 10), _BLUE)


def test_a_heic_file_is_refused_by_its_first_bytes(monkeypatch):
    """The service refuses HEIC before the decoder runs, and asks for a JPEG
    or a PNG."""

    def no_run(*args, **kwargs):
        raise AssertionError("the decoder ran")

    monkeypatch.setattr(subprocess, "run", no_run)
    refusal = _refused(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")

    assert refusal.cause == "heic"
    assert "Export the image as JPEG or PNG" in refusal.refused


def test_a_file_in_another_format_is_refused():
    refusal = _refused(b"flowchart LR\n  a --> b\n")

    assert refusal.cause == "format"


@pytest.mark.parametrize(
    ("width", "height"),
    [(16_385, 1), (1, 16_385), (7_072, 7_071), (20_000, 20_000)],
)
def test_an_image_above_the_limits_is_refused_before_the_pixel_decode(
    width, height
):
    """A PNG above 16,384 px on a side or above 50 megapixels is refused
    from its header. Its pixel data holds one row, so a decode of the pixels
    would fail as ``undecodable`` and not as ``too_large``."""
    refusal = _refused(_png(width, height, rows=1))

    assert refusal.cause == "too_large"
    assert f"{width:,} × {height:,} px" in refusal.refused
    assert "16,384 px on a side and 50 megapixels" in refusal.refused


@pytest.mark.parametrize(("width", "height"), [(16_384, 1), (7_071, 7_071)])
def test_an_image_at_the_limits_decodes(width, height):
    """16,384 px on a side and 49,999,041 pixels are inside the limits."""
    reading = _decoded(_made("png", width, height))

    assert reading.source_size == (width, height)
    assert max(reading.sent_size) == 2_576


def _with_exif_orientation(jpeg: bytes, orientation: int) -> bytes:
    """``jpeg`` with an EXIF segment that holds ``orientation``."""
    tiff = (
        b"MM\x00\x2a\x00\x00\x00\x08"
        + struct.pack(">H", 1)
        + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
        + struct.pack(">I", 0)
    )
    body = b"Exif\x00\x00" + tiff
    return jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + jpeg[2:]


def test_a_rotated_jpeg_reaches_the_png_upright():
    """EXIF orientation 6 turns the image 90° clockwise: the left half of the
    stored pixels becomes the top half, and the width and the height swap."""
    reading = _decoded(_with_exif_orientation(_made("jpeg", 64, 32), 6))

    assert reading.source_size == reading.sent_size == (32, 64)
    assert _near(_pixel(reading.png, 16, 4), _RED)
    assert _near(_pixel(reading.png, 16, 60), _BLUE)


def test_the_png_holds_no_icc_exif_text_or_trailing_data():
    """A source PNG with an ICC profile, EXIF data, a text chunk and bytes
    after its end becomes a PNG of pixel data only."""
    source = _png(
        8,
        8,
        _chunk(b"iCCP", b"profile\x00\x00" + zlib.compress(b"an ICC profile")),
        _chunk(b"eXIf", b"MM\x00\x2a\x00\x00\x00\x08\x00\x00"),
        _chunk(b"tEXt", b"Comment\x00a secret note"),
    ) + (b"TRAILING-SECRET" * 100)

    reading = _decoded(source)

    assert [kind for kind, _ in _chunks(reading.png)] == [b"IHDR", b"IDAT", b"IEND"]
    assert b"SECRET" not in reading.png
    assert b"secret" not in reading.png


def test_a_jpeg_with_exif_becomes_a_png_with_no_exif():
    reading = _decoded(_with_exif_orientation(_made("jpeg", 16, 16), 1))

    assert [kind for kind, _ in _chunks(reading.png)] == [b"IHDR", b"IDAT", b"IEND"]


def test_an_animated_gif_keeps_its_first_frame():
    reading = _decoded(_made("gif", 20, 10, "frames"))

    assert _near(_pixel(reading.png, 10, 5), _RED)


def test_a_long_edge_above_2576_px_becomes_2576_px():
    reading = _decoded(_made("png", 3_000, 1_000))

    assert reading.source_size == (3_000, 1_000)
    assert reading.sent_size == (2_576, 859)


def test_a_png_above_3_75_mb_shrinks_in_80_percent_steps():
    """Random RGB pixels at 2,576 px give a PNG of about 20 MB. Each step
    takes the long edge to 80 %: 2,060, 1,648, 1,318, then 1,054 px."""
    reading = _decoded(_made("jpeg", 2_576, 2_576, "noise"))

    assert reading.source_size == (2_576, 2_576)
    assert reading.sent_size[0] in (2_060, 1_648, 1_318, 1_054)
    assert reading.sent_size[0] == reading.sent_size[1]
    assert len(reading.png) <= 3_750_000


def test_an_image_still_above_3_75_mb_below_1024_px_is_refused():
    """Random RGBA pixels at 1,100 px give a PNG of about 4.8 MB, and the
    next step, 880 px, is below 1,024 px."""
    refusal = _refused(_made("png", 1_100, 1_100, "noise"))

    assert refusal.cause == "too_detailed"
    assert "3.75 MB at a long edge of 1,024 px" in refusal.refused


def test_the_decoder_reaches_no_file_socket_or_process(tmp_path):
    """A static probe under the launcher's table for the decoder cannot open
    ``secret.key`` by any open call, connect a Unix socket or a loopback
    port, or start a process, and its address space is 512 MiB."""
    secret = tmp_path / "secret.key"
    secret.write_text("a secret")
    with (
        socket.socket(socket.AF_UNIX) as unix,
        socket.socket() as tcp,
    ):
        unix.bind(str(tmp_path / "service.sock"))
        unix.listen()
        tcp.bind(("127.0.0.1", 0))
        tcp.listen()
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                sandbox.__file__,
                "image-decoder",
                str(_PROBE),
                str(secret),
                str(tmp_path / "service.sock"),
                str(tcp.getsockname()[1]),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env={},
            check=False,
        )

    assert json.loads(done.stdout) == {
        "open": 13,
        "openat": 13,
        "openat2": 13,
        "creat": 13,
        "read the file": 13,
        "connect a Unix socket": 13,
        "connect on loopback": 13,
        "start a process": 1,
        "memory limit": 512 * 1024**2,
    }
    assert not (tmp_path / "secret.key.new").exists()


def test_a_decoder_that_is_not_built_is_an_install_fault(monkeypatch, tmp_path):
    monkeypatch.setattr(images, "DECODER", tmp_path / "katra-image-decoder")

    with pytest.raises(ImageDecoderMissing, match="cargo build"):
        decode_image(_png(1, 1))


def test_a_launcher_fault_is_an_install_fault(monkeypatch):
    def fault(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, sandbox.FAULT_EXIT, b"", b"the sandbox of image-decoder: refused"
        )

    monkeypatch.setattr(subprocess, "run", fault)
    with pytest.raises(ImageDecoderMissing, match="refused"):
        decode_image(_png(1, 1))


@pytest.mark.parametrize(
    ("code", "stdout", "stderr"),
    [
        pytest.param(-6, b"", b"", id="an abort at the memory limit"),
        pytest.param(0, b"not json\n\x89PNG", b"", id="no header"),
        pytest.param(
            0,
            b'{"source_size":[1,1],"sent_size":[9,9]}\n' + _png(1, 1),
            b"",
            id="a PNG of another size",
        ),
        pytest.param(
            0, b'{"source_size":[1,1],"sent_size":[1,1]}\nGIF89a', b"", id="no PNG"
        ),
        pytest.param(3, b"", b'{"refused":"other"}\n', id="a cause not listed"),
        pytest.param(3, b"", b"", id="no refusal line"),
    ],
)
def test_each_other_end_of_the_decoder_is_an_image_that_does_not_decode(
    monkeypatch, code, stdout, stderr
):
    """The service reads the decoder's output in its two shapes only, and
    refuses each other output as an image that does not decode."""

    def ended(argv, **kwargs):
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", ended)

    assert _refused(_png(1, 1)).cause == "undecodable"
