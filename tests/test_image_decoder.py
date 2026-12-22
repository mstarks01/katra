"""The image decoder in its sandbox (#2589).

Each test image comes from ``test_images``, a test binary of the decoder's
crate that writes an image with the ``image`` crate's encoders, or from the
PNG writer below. ``cargo build --release --locked``, run in
``image_decoder/``, builds the decoder and the two test binaries.
"""

from __future__ import annotations

import errno
import json
import os
import re
import socket
import struct
import subprocess
import zlib
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from katra import images, sandbox, sandbox_runner
from katra.images import (
    DecodedImage,
    ImageDecoderMissing,
    ImageRefusal,
    Size,
    decode_image,
)
from tests.factories import HANG_SECONDS
from tests.image_checks import png_chunk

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
        timeout=HANG_SECONDS,
    ).stdout


def _png(width: int, height: int, *extra: bytes, rows: int | None = None) -> bytes:
    """A white RGB PNG with the chunks ``extra`` before its pixel data.
    ``rows`` limits the pixel data to that many rows."""
    raw = (b"\x00" + b"\xff" * 3 * width) * (height if rows is None else rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + b"".join(extra)
        + png_chunk(b"IDAT", zlib.compress(raw))
        + png_chunk(b"IEND", b"")
    )


def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    """Each chunk of ``png``: its type and its data."""
    found, at = [], 8
    while at < len(png):
        (length,) = struct.unpack(">I", png[at : at + 4])
        found.append((png[at + 4 : at + 8], png[at + 8 : at + 8 + length]))
        at += 12 + length
    return found


def _pixel(png: bytes, x: int, y: int, channels: int = 3) -> tuple[int, ...]:
    """The first ``channels`` values at ``x``, ``y`` of an 8-bit RGB or RGBA
    PNG: the RGB colour by default."""
    chunks = _chunks(png)
    width, _, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
    assert depth == 8
    step = {2: 3, 6: 4}[colour]
    raw = zlib.decompress(b"".join(data for kind, data in chunks if kind == b"IDAT"))
    stride = width * step
    previous = bytearray(stride)
    for row in range(y + 1):
        stored = raw[row * (stride + 1) : (row + 1) * (stride + 1)]
        kind, line = stored[0], bytearray(stored[1:])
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
    return tuple(previous[x * step : x * step + channels])


def _alpha(png: bytes, x: int, y: int) -> int:
    """The alpha at ``x``, ``y`` of an 8-bit RGBA PNG."""
    return _pixel(png, x, y, channels=4)[3]


def _near(colour: tuple[int, ...], expected: tuple[int, ...]) -> bool:
    return all(abs(a - b) <= 40 for a, b in zip(colour, expected, strict=True))


def _decoded(data: bytes) -> DecodedImage:
    decoded = decode_image(data)
    assert isinstance(decoded, DecodedImage), decoded
    return decoded


def _refused(data: bytes) -> ImageRefusal:
    decoded = decode_image(data)
    assert isinstance(decoded, ImageRefusal), decoded
    return decoded


@pytest.mark.parametrize("fmt", ["png", "jpeg", "webp", "gif", "bmp", "tiff"])
def test_each_of_the_six_formats_becomes_a_png(fmt):
    """An image of each format reaches the PNG with its size and its
    colours."""
    decoded = _decoded(_made(fmt, 40, 20))

    assert decoded.source_size == decoded.sent_size == Size(width=40, height=20)
    assert decoded.png.startswith(b"\x89PNG\r\n\x1a\n")
    assert _near(_pixel(decoded.png, 2, 10), _RED)
    assert _near(_pixel(decoded.png, 37, 10), _BLUE)


def test_a_heic_file_is_refused_by_its_first_bytes(monkeypatch):
    """The service refuses HEIC before the decoder runs, and asks for a JPEG
    or a PNG."""

    def no_run(parser, argv, data, limits, **kwargs):
        raise AssertionError("the decoder ran")

    monkeypatch.setattr(sandbox_runner, "run", no_run)
    refusal = _refused(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")

    assert refusal.cause == "heic"
    assert "Export the image as JPEG or PNG" in refusal.message


class _Ran(Exception):
    """The decoder would run."""


def _no_decoder(monkeypatch) -> None:
    """Stop at the decoder's run, with a decoder path that exists."""

    def ran(parser, argv, data, limits, **kwargs):
        raise _Ran

    monkeypatch.setattr(sandbox_runner, "run", ran)
    monkeypatch.setattr(images, "DECODER", Path(__file__))


def _past_the_upload_limit(monkeypatch) -> None:
    """Lift MAX_IMAGE_BYTES for a test of the decoder's own limits, whose
    file is larger than the service lets reach the decoder."""
    monkeypatch.setattr(images, "MAX_IMAGE_BYTES", 10**9)


def test_a_file_above_the_upload_limit_never_reaches_the_decoder(monkeypatch):
    """A file above MAX_IMAGE_BYTES, such as an uncompressed TIFF, is refused
    before the decoder runs, with the words of TOO_LARGE_FILE."""
    _no_decoder(monkeypatch)
    refusal = images.decode_image(b"II*\x00" + bytes(images.MAX_IMAGE_BYTES - 3))
    assert refusal == ImageRefusal(images.TOO_LARGE_FILE, "too_large")
    assert "10 MB" in refusal.message


def test_a_file_at_the_upload_limit_reaches_the_decoder(monkeypatch):
    _no_decoder(monkeypatch)
    with pytest.raises(_Ran):
        images.decode_image(b"II*\x00" + bytes(images.MAX_IMAGE_BYTES - 4))


def test_a_file_in_another_format_is_refused():
    refusal = _refused(b"flowchart LR\n  a --> b\n")

    assert refusal.cause == "format"


@pytest.mark.parametrize(
    ("width", "height"),
    [(16_385, 1), (1, 16_385), (7_072, 7_071), (20_000, 20_000)],
)
def test_an_image_above_the_limits_is_refused_before_the_pixel_decode(width, height):
    """A PNG above 16,384 px on a side or above 50 megapixels is refused
    from its header. Its pixel data holds one row, so a decode of the pixels
    would fail as ``undecodable`` and not as ``too_large``."""
    refusal = _refused(_png(width, height, rows=1))

    assert refusal.cause == "too_large"
    assert f"{width:,} × {height:,} px" in refusal.message
    assert "16,384 px on a side, 50 megapixels and 200 MB" in refusal.message
    assert "512 MiB of memory of the decoder" in refusal.message


def test_an_image_above_200_mb_of_pixel_data_is_refused_before_the_pixel_decode():
    """A 16-bit RGBA PNG of 5,200 × 5,200 px is 27 megapixels and 216 MB of
    pixel data. Its pixel data holds no row."""
    header = struct.pack(">IIBBBBB", 5_200, 5_200, 16, 6, 0, 0, 0)
    source = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", zlib.compress(b""))
        + png_chunk(b"IEND", b"")
    )

    assert _refused(source).cause == "too_large"


@pytest.mark.parametrize(("width", "height"), [(16_384, 1), (7_071, 7_071)])
def test_an_image_at_the_limits_decodes(width, height):
    """16,384 px on a side and 49,999,041 pixels are inside the limits."""
    decoded = _decoded(_made("png", width, height))

    assert decoded.source_size == Size(width=width, height=height)
    assert max(decoded.sent_size.width, decoded.sent_size.height) == 2_576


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
    decoded = _decoded(_with_exif_orientation(_made("jpeg", 64, 32), 6))

    assert decoded.source_size == decoded.sent_size == Size(width=32, height=64)
    assert _near(_pixel(decoded.png, 16, 4), _RED)
    assert _near(_pixel(decoded.png, 16, 60), _BLUE)


def test_the_png_holds_no_icc_exif_text_or_trailing_data():
    """A source PNG with an ICC profile, EXIF data, a text chunk and bytes
    after its end becomes a PNG of pixel data only."""
    source = _png(
        8,
        8,
        png_chunk(b"iCCP", b"profile\x00\x00" + zlib.compress(b"an ICC profile")),
        png_chunk(b"eXIf", b"MM\x00\x2a\x00\x00\x00\x08\x00\x00"),
        png_chunk(b"tEXt", b"Comment\x00a secret note"),
    ) + (b"TRAILING-SECRET" * 100)

    decoded = _decoded(source)

    assert [kind for kind, _ in _chunks(decoded.png)] == [b"IHDR", b"IDAT", b"IEND"]
    assert b"SECRET" not in decoded.png
    assert b"secret" not in decoded.png


def test_a_jpeg_with_exif_becomes_a_png_with_no_exif():
    decoded = _decoded(_with_exif_orientation(_made("jpeg", 16, 16), 1))

    assert [kind for kind, _ in _chunks(decoded.png)] == [b"IHDR", b"IDAT", b"IEND"]


def test_an_animated_gif_keeps_its_first_frame():
    decoded = _decoded(_made("gif", 20, 10, "frames"))

    assert _near(_pixel(decoded.png, 10, 5), _RED)


def test_a_long_edge_above_2576_px_becomes_2576_px():
    decoded = _decoded(_made("png", 3_000, 1_000))

    assert decoded.source_size == Size(width=3_000, height=1_000)
    assert decoded.sent_size == Size(width=2_576, height=859)


def test_a_png_above_3_75_mb_shrinks_in_80_percent_steps(monkeypatch):
    """Random RGB pixels at 2,576 px give a PNG of about 20 MB. Each step
    takes the long edge to 80 %: 2,060, 1,648, 1,318, then 1,054 px. A JPEG
    of random pixels can be above MAX_IMAGE_BYTES, so the test lifts it."""
    _past_the_upload_limit(monkeypatch)
    decoded = _decoded(_made("jpeg", 2_576, 2_576, "noise"))

    assert decoded.source_size == Size(width=2_576, height=2_576)
    assert decoded.sent_size.width in (2_060, 1_648, 1_318, 1_054)
    assert decoded.sent_size.width == decoded.sent_size.height
    assert len(decoded.png) <= 3_750_000


@pytest.mark.parametrize("edge", [1_100, 1_000])
def test_an_image_still_above_3_75_mb_below_1024_px_is_refused(edge):
    """Random RGBA pixels at 1,100 px or 1,000 px give a PNG above 3.75 MB,
    and the next step is below 1,024 px. The message names the long edge of
    the last PNG, so it never names a size above the source."""
    refusal = _refused(_made("png", edge, edge, "noise"))

    assert refusal.cause == "too_detailed"
    assert f"3.75 MB at a long edge of {edge:,} px" in refusal.message


def test_a_decode_that_does_not_fit_in_the_memory_budget_is_refused_first(
    monkeypatch,
):
    """An uncompressed RGBA TIFF of 7,071 × 7,071 px is 200 MB of file and
    200 MB of pixels. The TIFF decoder holds the pixels twice, so the decode
    does not fit in 512 MiB, and the decoder refuses it before the decode. The
    service refuses such a file before the decoder (MAX_IMAGE_BYTES), so the
    test lifts that limit to reach the decoder's own budget."""
    _past_the_upload_limit(monkeypatch)
    refusal = _refused(_made("tiff", 7_071, 7_071))

    assert refusal.cause == "too_large"
    assert "512 MiB of memory" in refusal.message


def test_a_decode_inside_the_memory_budget_decodes_under_the_limit(monkeypatch):
    """An uncompressed RGBA TIFF of 6,000 × 6,000 px is 144 MB of file and
    144 MB of pixels. It fits in the budget, and it decodes under the 512 MiB
    limit of the sandbox. The test lifts MAX_IMAGE_BYTES, as the test above
    does."""
    _past_the_upload_limit(monkeypatch)
    decoded = _decoded(_made("tiff", 6_000, 6_000))

    assert decoded.sent_size == Size(width=2_576, height=2_576)


def test_the_decoder_reaches_no_file_socket_process_or_program(tmp_path):
    """A static probe under the decoder's filter can make no call outside
    the allowed set. It cannot open, read, stat, truncate, delete or rename
    ``secret.key``, connect a socket, start a process, run a program, read
    the limits of its parent, set its CPUs or its priority, make a memory
    file, call ``bpf``, or add a filter with a flag. Its second filter
    refuses an ``execveat`` of an absolute path on each descriptor from 0
    to 63. A call newer than ``fchmodat2`` gets ``ENOSYS``. A map of 64 MiB
    works, and a map of 600 MiB is past the 512 MiB limit."""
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
            sandbox.command(
                "image-decoder",
                str(_PROBE),
                str(secret),
                str(tmp_path / "service.sock"),
                str(tcp.getsockname()[1]),
                str(os.getpid()),
            ),
            capture_output=True,
            text=True,
            timeout=HANG_SECONDS,
            env={},
            check=False,
        )

    refused = {
        "open",
        "openat",
        "openat2",
        "creat",
        "read the file",
        "stat the file",
        "truncate",
        "unlink",
        "rename",
        "connect a Unix socket",
        "connect on loopback",
        "start a process",
        "execve",
        "execveat of stdin",
        "execveat of an absolute path",
        "a seccomp call with a flag",
        "read the limits of the parent",
        "set the CPUs of itself",
        "set the priority of itself",
        "make a memory file",
        "bpf",
    }
    assert json.loads(done.stdout) == {
        **dict.fromkeys(refused, errno.EPERM),
        "a call newer than fchmodat2": errno.ENOSYS,
        "map 64 MiB": 0,
        "map 600 MiB": errno.ENOMEM,
    }
    assert not (tmp_path / "secret.key.new").exists()
    assert secret.read_text() == "a secret"


def test_each_confinement_row_holds_the_table_of_its_mode():
    """An ``allow`` row holds a set of calls, and a ``deny`` row holds a
    table of calls to errnos."""
    for confinement in sandbox.CONFINEMENTS.values():
        shape = frozenset if confinement.mode == "allow" else dict
        assert isinstance(confinement.calls, shape), confinement


def _rust_constant(name: str, module: str = "main.rs") -> int:
    """The value of the integer constant ``name`` of a module of the decoder."""
    source = (REPO_ROOT / "image_decoder" / "src" / module).read_text("utf-8")
    (value,) = re.findall(
        rf"^(?:pub )?const {name}: \w+ = ([0-9_]+);$", source, re.MULTILINE
    )
    return int(value)


def test_the_second_filter_reads_the_launcher_s_call_numbers():
    """The call numbers of the decoder's second filter are the launcher's."""
    assert sandbox._X86_64["seccomp"] == _rust_constant("SYS_SECCOMP", "lockdown.rs")
    assert sandbox._X86_64["execveat"] == _rust_constant("SYS_EXECVEAT", "lockdown.rs")


@pytest.mark.parametrize(("fmt", "padding"), [("jpeg", 32), ("gif", 80)])
def test_a_format_that_holds_more_copies_is_refused_before_the_decode(
    monkeypatch, fmt, padding
):
    """A progressive JPEG can hold three copies of its pixel data, and a GIF
    frame inside a larger canvas two. So a 50-megapixel JPEG with 32 MiB of
    source, or a GIF with 80 MiB, does not fit in 512 MiB. With one copy each
    would fit. The file is above MAX_IMAGE_BYTES, so the test lifts it, and
    the refusal is the decoder's memory refusal, not the service's size one."""
    _past_the_upload_limit(monkeypatch)
    refusal = _refused(_made(fmt, 7_071, 7_071) + bytes(padding * 1024**2))

    assert refusal.cause == "too_large"
    assert "512 MiB of memory" in refusal.message


def test_the_decoder_puts_on_its_second_filter_as_its_first_step():
    """The first statement of the decoder's ``main`` is the call that puts on
    the filter that refuses each ``execveat``, before the read of stdin."""
    source = (REPO_ROOT / "image_decoder" / "src" / "main.rs").read_text("utf-8")
    body = source.split("fn main() -> ExitCode {", 1)[1]

    assert body.lstrip().startswith("if let Err(error) = lockdown::refuse_exec()")


def test_the_service_reads_the_decoder_s_own_limits():
    """The largest PNG, its longest edge, the exit code of a refusal and the
    exit code of a filter that cannot start are the decoder's constants."""
    assert images._MAX_PNG_BYTES == _rust_constant("MAX_PNG_BYTES")
    assert images.MAX_SENT_EDGE == _rust_constant("LONG_EDGE")
    assert images._REFUSED == _rust_constant("REFUSED")
    assert sandbox.FAULT_EXIT == _rust_constant("FAULT_EXIT")
    assert images.MAX_ICON_SIDE == _rust_constant("MAX_ICON_SIDE")


@pytest.mark.parametrize(
    ("width", "height", "inside", "outside"),
    [
        (128, 64, [(0, 8), (31, 23)], [(16, 7), (16, 24)]),
        (64, 128, [(8, 0), (23, 31)], [(7, 16), (24, 16)]),
    ],
)
def test_an_icon_centres_the_image_in_a_transparent_square(
    width, height, inside, outside
):
    """An icon of 32 px holds the image at the largest size that fits with
    its ratio, in the middle of the square, and transparent pixels around
    it."""
    decoded = decode_image(_made("png", width, height), square=32)

    assert isinstance(decoded, DecodedImage), decoded
    assert (decoded.source_size, decoded.sent_size) == (
        Size(width=width, height=height),
        Size(width=32, height=32),
    )
    header = _chunks(decoded.png)[0][1]
    assert struct.unpack(">IIBB", header[:10]) == (32, 32, 8, 6)
    assert [_alpha(decoded.png, x, y) for x, y in inside] == [255, 255]
    assert [_alpha(decoded.png, x, y) for x, y in outside] == [0, 0]


def test_an_icon_of_180_px_scales_a_small_image_up():
    decoded = decode_image(_made("png", 64, 64), square=180)

    assert isinstance(decoded, DecodedImage), decoded
    assert decoded.sent_size == Size(width=180, height=180)
    assert _alpha(decoded.png, 0, 0) == 255
    assert _near(_pixel(decoded.png, 10, 90), _RED)
    assert _near(_pixel(decoded.png, 170, 90), _BLUE)


@pytest.mark.parametrize("side", [0, images.MAX_ICON_SIDE + 1])
def test_an_icon_side_outside_the_range_never_reaches_the_decoder(side):
    with pytest.raises(ValueError, match="side of an icon"):
        decode_image(_png(64, 64), square=side)


def test_a_decoder_that_is_not_built_is_an_install_fault(monkeypatch, tmp_path):
    monkeypatch.setattr(images, "DECODER", tmp_path / "katra-image-decoder")

    with pytest.raises(ImageDecoderMissing, match="cargo build"):
        decode_image(_png(1, 1))


def test_a_refusal_line_too_deep_to_parse_does_not_decode(monkeypatch):
    """A refusal line too deep for the JSON parser is an image that does not
    decode. Python 3.11 raises ``RecursionError`` at 1,000 levels, inside
    the stderr limit; the test raises it at each version."""

    def refused(parser, argv, data, limits, **kwargs):
        return subprocess.CompletedProcess(argv, 3, b"", b"[[[]]]\n")

    def too_deep(text):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(sandbox_runner, "run", refused)
    monkeypatch.setattr(json, "loads", too_deep)

    assert _refused(_png(1, 1)).cause == "undecodable"


def test_a_launcher_fault_is_an_install_fault(monkeypatch):
    def fault(parser, argv, data, limits, **kwargs):
        return subprocess.CompletedProcess(
            argv, sandbox.FAULT_EXIT, b"", b"the sandbox of image-decoder: refused"
        )

    monkeypatch.setattr(sandbox_runner, "run", fault)
    with pytest.raises(ImageDecoderMissing, match="refused"):
        decode_image(_png(1, 1))


def test_a_python_that_cannot_start_the_launcher_is_an_install_fault(monkeypatch):
    def denied(parser, argv, data, limits, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(sandbox_runner, "run", denied)
    with pytest.raises(ImageDecoderMissing, match="Permission denied"):
        decode_image(_png(1, 1))


def test_a_decode_past_the_time_limit_is_refused(monkeypatch):
    def slow(parser, argv, data, limits, **kwargs):
        raise subprocess.TimeoutExpired(argv, images.DECODE_TIMEOUT_SECONDS)

    monkeypatch.setattr(sandbox_runner, "run", slow)
    refusal = _refused(_png(1, 1))

    assert refusal.cause == "timeout"
    assert "longer than 20 s" in refusal.message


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
        pytest.param(
            0,
            b'{"source_size":[true,true],"sent_size":[true,true]}\n' + _png(1, 1),
            b"",
            id="a size of booleans",
        ),
        pytest.param(0, b"[" * 100_000 + b"\n", b"", id="a deep header"),
        pytest.param(3, b"", b'{"refused":"other"}\n', id="a cause not listed"),
        pytest.param(
            3,
            b"",
            b'{"refused":"too_large","width":1,"height":1,"max_side":Infinity,'
            b'"max_pixels":1,"max_bytes":1}\n',
            id="a limit that is not a number",
        ),
        pytest.param(
            3,
            b"",
            b'{"refused":"too_large","width":1,"height":1,"max_side":true,'
            b'"max_pixels":1,"max_bytes":1}\n',
            id="a limit of a boolean",
        ),
        pytest.param(3, b"", b"", id="no refusal line"),
    ],
)
def test_each_other_end_of_the_decoder_is_an_image_that_does_not_decode(
    monkeypatch, code, stdout, stderr
):
    """The service reads the decoder's output in its two shapes only, and
    refuses each other output as an image that does not decode."""

    def ended(parser, argv, data, limits, **kwargs):
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    monkeypatch.setattr(sandbox_runner, "run", ended)

    assert _refused(_png(1, 1)).cause == "undecodable"
