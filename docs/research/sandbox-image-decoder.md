# The image decoder of the sandbox (#2568)

**Question.** Which decoder reads PNG, JPEG, WebP, GIF, BMP and TIFF, and
writes PNG, in the sandbox of
[#2549](https://github.com/mstarks01/katra/issues/2549)? The image-upload map
([#2573](https://github.com/mstarks01/katra/issues/2573)) needs this answer.
[#2566](https://github.com/mstarks01/katra/issues/2566) decision 2 sets the
job of the decoder: it decodes each upload, keeps the first frame of an
animated GIF, removes metadata and the data after the image, and writes PNG.
Decision 7 adds a hard pixel limit that also stops a decompression bomb.

**Method.** The comparison reads primary sources only: the source code at a
release tag, the published package metadata, and the GitHub Advisory Database.
The date of the record is 2026-12-05. The five-year window starts on
2021-12-05. The probe made no model call.

- Pillow 13.0.0, from the wheel
  `pillow-13.0.0-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl`
  (SHA-256 `5f56499c…c15b582`), and the tag
  [`13.0.0`](https://github.com/python-pillow/Pillow/tree/13.0.0).
- The Rust `image` crate 0.25.10 and its decoders `png` 0.18.1, `zune-jpeg`
  0.5.15, `image-webp` 0.2.5, `gif` 0.14.2 and `tiff` 0.11.3, from the
  `.crate` files on crates.io, and the tag
  [`v0.25.10`](https://github.com/image-rs/image/tree/v0.25.10).

Katra does not use Pillow today: `uv.lock` has no `pillow` package.

## Summary

| Property | Pillow 13.0.0 | Rust `image` 0.25.10, as a small binary |
| --- | --- | --- |
| Language of the decoders | C: Pillow's own decoders, and the bundled libjpeg, libpng, libwebp and libtiff | Rust. Only the SIMD paths of `zune-jpeg` and two casts in `tiff` use `unsafe` |
| Reads the six formats | Yes | Yes |
| Writes PNG | Yes | Yes |
| Advisories in five years | 75 distinct; 14 touch the read path of the six formats | 0 for `image` and for each of its five decoders |
| A limit before the full decode | A pixel count from the header, at `Image.open`. Above the limit it only warns; above two times the limit it raises | A strict width and height limit before the decode, and a 512 MiB allocation limit before the output buffer |
| Metadata in the PNG output | The ICC profile and the transparency pass through by default | No metadata unless the code asks for it |
| Licence | MIT-CMU | MIT OR Apache-2.0; `tiff` is MIT; `zune-jpeg` also offers Zlib |
| Size added to the image | 20 MiB installed (wheel 7.1 MB) | Not measured |

## Pillow 13.0.0

### Formats

The wheel holds a plugin for each of the six formats: `PngImagePlugin`,
`JpegImagePlugin`, `WebPImagePlugin`, `GifImagePlugin`, `BmpImagePlugin` and
`TiffImagePlugin`
([source](https://github.com/python-pillow/Pillow/tree/13.0.0/src/PIL)). The
handbook lists the read and write support of each format
([image file formats](https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html)).

`Image.open` tries every registered format, unless the caller gives the
`formats` argument. That argument limits the set of plugins that `Image.open`
tries
([`Image.open`](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/Image.py#L3600-L3700)).
The PNG plugin also reads APNG, so `formats=["PNG"]` still admits APNG
(see GHSA-5xm2-6676-qcp9 below).

The wheel bundles C libraries in `pillow.libs/`: libjpeg, libpng16, libwebp,
libtiff, libopenjp2, libavif, libfreetype, libharfbuzz, liblcms2, libzstd and
liblzma (the wheel above, measured).

### Advisories

The GitHub Advisory Database lists 75 distinct advisories for the `pip`
package `pillow` with a publication date on or after 2021-12-05
([query](https://github.com/advisories?query=ecosystem%3Apip+pillow)). The
count leaves out GHSA-56pw-mpj4-fxww, a duplicate of the libwebp advisory, and
the older CVEs that the database imported in 2022. Of the 75, 7 are critical,
45 are high, 22 are medium and 1 is low. Most of the 75 were published in July,
October and November 2026. The first fixed version of each advisory that this
record opened is 13.0.0.

These 14 advisories touch the read path of the six formats. Each link is the
primary record.

| Advisory | Format | Fault |
| --- | --- | --- |
| [CVE-2022-45198](https://github.com/advisories/GHSA-m2vv-5vj5-2hm7) | GIF | Data amplification |
| [CVE-2022-45199](https://github.com/advisories/GHSA-q4mp-jvh2-76fj) | TIFF | DoS via the SAMPLESPERPIXEL tag |
| [CVE-2023-4863](https://github.com/advisories/GHSA-j7hp-h8jx-5ppr) | WebP | Out-of-bounds write in the bundled libwebp |
| [CVE-2026-112403](https://github.com/advisories/GHSA-8g5g-8vmr-9782) | JPEG | Critical heap overflow in `ImagingJpegDecode`. `draft()` and `thumbnail()` reach it |
| [CVE-2026-96639](https://github.com/advisories/GHSA-v9pv-5gc8-w2m6) | multi-frame | Critical out-of-bounds write: stale frame storage after a mode change |
| [CVE-2026-112400](https://github.com/advisories/GHSA-65qm-jvmh-6pqg) | GIF | `seek` keeps a rejected size after the bomb error |
| [CVE-2026-112401](https://github.com/advisories/GHSA-74r2-7ff9-mjj2) | GIF | Quadratic comment concatenation in `Image.open` |
| [CVE-2026-112399](https://github.com/advisories/GHSA-5xm2-6676-qcp9) | APNG | Full canvas allocation before the bomb check |
| [CVE-2026-96643](https://github.com/advisories/GHSA-g4qv-2jxx-769h) | PNG | Quadratic EXIF parse of an eXIf chunk |
| [CVE-2026-96638](https://github.com/advisories/GHSA-24rc-8hj2-v98c) | BMP | RLE memory amplification |
| [CVE-2026-112404](https://github.com/advisories/GHSA-c6hw-5grf-ff96) | TIFF | Out-of-bounds read leaks heap memory into pixels |
| [CVE-2026-112897](https://github.com/advisories/GHSA-q45j-58j2-45rg) | TIFF | Uninitialized memory as pixels |
| [CVE-2026-112395](https://github.com/advisories/GHSA-462x-pgg6-55fp) | TIFF | Tiled decoder reads past the tile buffer |
| [CVE-2026-128066](https://github.com/advisories/GHSA-wqgw-9xfh-qf2g) | TIFF | A 144 KB file holds 1.6 GiB at `Image.open` |

The list does not include CVEs in the bundled C libraries that Pillow did not
publish as its own advisory, except CVE-2023-4863. A full count of those
needs the advisories of each library.

### A limit before the full decode

`Image.MAX_IMAGE_PIXELS` is 89,478,485 pixels by default
([`Image.py` line 85](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/Image.py#L85)).
`Image.open` calls `_decompression_bomb_check(im.size)` on the size from the
header, before `load()` decodes the pixels
([line 3693](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/Image.py#L3693)).
The check raises `DecompressionBombError` above two times the limit. Between
one and two times the limit, it only issues a `DecompressionBombWarning`
([lines 3577-3597](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/Image.py#L3577-L3597)).
So a hard limit needs one of two settings: set `MAX_IMAGE_PIXELS` to half the
hard limit, or turn the warning into an error.

The check reads the dimensions only. Five advisories in the table above are
allocations that the check does not see: GIF data amplification, the GIF
`seek` size, the APNG canvas, the BMP RLE expansion and the TIFF IFD memory.

### Metadata in the PNG output

The PNG writer copies the ICC profile and the transparency from `im.info`
when the caller does not override them
([`PngImagePlugin.py` line 1453](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/PngImagePlugin.py#L1453),
[line 1487](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/PngImagePlugin.py#L1487)).
It writes `dpi`, `exif` and text chunks only when the caller passes them
([line 1529](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/PngImagePlugin.py#L1529),
[line 1546](https://github.com/python-pillow/Pillow/blob/13.0.0/src/PIL/PngImagePlugin.py#L1546)).
So the code must clear `im.info`, or copy the pixels into a new image, before
it saves. The PNG writer writes only the pixel data, so the data after the
image in the source file does not pass through.

### Licence

The package metadata states `License-Expression: MIT-CMU`
([PyPI](https://pypi.org/project/pillow/13.0.0/),
[LICENSE](https://github.com/python-pillow/Pillow/blob/13.0.0/LICENSE)).

### Size

The x86-64 wheel for CPython 3.13 is 7,142,544 bytes
([PyPI JSON](https://pypi.org/pypi/pillow/13.0.0/json)). Installed, it takes
20 MiB: 5.6 MiB for `PIL/` and 15 MiB for `pillow.libs/` (measured with
`du -sh` on the extracted wheel). The `python-deps` stage of the `Dockerfile`
can delete the unused plugins and libraries through
`[tool.katra.image-cuts]` (ADR 0161).

## Rust `image` 0.25.10 as a small binary

### Formats

The `default-formats` feature covers AVIF, BMP, EXR, Farbfeld, GIF, HDR, ICO,
JPEG, PNG, PNM, QOI, TGA, TIFF and WebP. Each format has its own feature
([`Cargo.toml`](https://github.com/image-rs/image/blob/v0.25.10/Cargo.toml),
[codec table](https://github.com/image-rs/image/blob/v0.25.10/src/lib.rs#L198-L218)).
A build with `default-features = false` and the features `png`, `jpeg`,
`webp`, `gif`, `bmp` and `tiff` holds the six decoders only, so no other
decoder is in the binary. The decoders are separate crates: `png`,
`zune-jpeg`, `image-webp`, `gif` and `tiff`. The BMP decoder is in `image`
itself.

### Memory safety

`png`, `gif` and `image-webp` set `#![forbid(unsafe_code)]`
([png](https://github.com/image-rs/image-png/blob/master/src/lib.rs),
[gif](https://github.com/image-rs/image-gif/blob/master/src/lib.rs),
[image-webp](https://github.com/image-rs/image-webp/blob/main/src/lib.rs)).
`zune-jpeg` forbids `unsafe` only when the `x86` and `neon` features are off
([`lib.rs` line 163](https://github.com/etemesi254/zune-image/blob/dev/crates/zune-jpeg/src/lib.rs)).
Both features are on by default, and `image` takes the default features of
`zune-jpeg`, so the JPEG path keeps its `unsafe` SIMD code. `tiff` has two
`unsafe` slice casts in `bytecast.rs`
([source](https://github.com/image-rs/image-tiff/blob/master/src/bytecast.rs)).
These facts come from the source of the `.crate` files listed above.

### Advisories

The GitHub Advisory Database lists two advisories for the `rust` package
`image`: CVE-2019-16138
([GHSA-m2pf-hprp-3vqm](https://github.com/advisories/GHSA-m2pf-hprp-3vqm))
and CVE-2020-35916
([GHSA-9wgh-vjj7-7433](https://github.com/advisories/GHSA-9wgh-vjj7-7433)).
Both are older than five years. The RustSec database holds the same two,
RUSTSEC-2019-0014 and RUSTSEC-2020-0073
([advisory-db](https://github.com/rustsec/advisory-db/tree/main/crates/image)).
The GitHub Advisory Database and OSV list no advisory for `png`, `zune-jpeg`,
`image-webp`, `gif` or `tiff`
([OSV query API](https://google.github.io/osv.dev/post-v1-query/)).

A short record is not proof of fewer faults. 56 Pillow advisories came
between July and November 2026. This record found no public audit of the
same size on the Rust decoders.

### A limit before the full decode

`image::Limits` has `max_image_width` and `max_image_height`, which are
strict, and `max_alloc`, which is best effort and defaults to 512 MiB
([`limits.rs`](https://github.com/image-rs/image/blob/v0.25.10/src/io/limits.rs)).
`ImageReader::decode` calls `limits.reserve(decoder.total_bytes())` and then
`decoder.set_limits(limits)` before it reads the pixels
([`image_reader_type.rs` lines 318-320](https://github.com/image-rs/image/blob/v0.25.10/src/io/image_reader_type.rs#L318-L320)).
The default `set_limits` checks the width and the height from the header
([`decoder.rs` lines 115-120](https://github.com/image-rs/image/blob/v0.25.10/src/io/decoder.rs#L115-L120)).
The PNG, JPEG, GIF and TIFF codecs also pass the limits to their decoder
(`check_dimensions` in `src/codecs/{png,gif,tiff}.rs` and
`src/codecs/jpeg/decoder.rs`). A limit failure is an `ImageError::Limits`, not
a warning.

The default `Limits` has no width or height limit, so the binary must set
them.

### Metadata in the PNG output

`DynamicImage` holds pixels only: `src/images/dynimage.rs` has no ICC or EXIF
field. The PNG encoder writes an ICC profile or EXIF data only when the code
calls `set_icc_profile` or `set_exif_metadata`
([`codecs/png.rs` lines 698-702 and 780](https://github.com/image-rs/image/blob/v0.25.10/src/codecs/png.rs#L698-L702)).
A decode to `DynamicImage` and an encode to PNG write no metadata. The GIF
decoder reads one frame, the first, in `read_image`
([`codecs/gif.rs` line 113](https://github.com/image-rs/image/blob/v0.25.10/src/codecs/gif.rs#L113)),
so `ImageReader::decode` of an animated GIF gives the first frame.

### Licence

`image`, `png`, `gif` and `image-webp` are `MIT OR Apache-2.0`. `tiff` is
`MIT`. `zune-jpeg` is `MIT OR Apache-2.0 OR Zlib`
(the `license` field of each `Cargo.toml` in the `.crate` files;
[crates.io](https://crates.io/crates/image)).

### Size

This record does not measure the size. The build needs a Rust toolchain, and
this session did not install one. The size stays an open fact. The build
would add one build stage from a pinned `rust` image, and one static binary to
the final stage. `tests/test_container_image.py` holds the stages and the
layers of the `Dockerfile` to a fixed list, so that test changes too.

## Recommendation

Use the Rust `image` crate as a small binary in the #2549 sandbox. Build it
with `default-features = false` and the six format features. Set
`max_image_width`, `max_image_height` and `max_alloc`. Reject a file whose
guessed format is not one of the six. Decode to `DynamicImage`, and write PNG
with no ICC or EXIF call.

The reason: the binary has no C decoder, it has no advisory in five years, its
limits fail before the pixel buffer, and its PNG output has no metadata by
default. Pillow needs three settings to reach the same contract
(`formats=`, a hard pixel limit, and a clear of `im.info`), and 14 advisories
in five years were on the read path of these six formats.

**The case against.** The Rust binary brings a second compiled language and a
new build stage, and its size is not measured. The short advisory record can
show less scrutiny, not fewer faults. The JPEG decoder still uses `unsafe` SIMD
code. `max_alloc` is best effort, so the sandbox memory limit stays the real
bound. Pillow is one `uv` dependency in the language of the service, and the
sandbox of #2549 contains a fault in either decoder.
