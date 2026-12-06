//! The image decoder of the service (#2589).
//!
//! The decoder reads one image on stdin and writes a PNG on stdout. It opens
//! no file: `katra.images.decode_image` runs it under the seccomp launcher of
//! ADR 0165, whose table for the decoder refuses each call that opens a file.
//!
//! The decoder reads PNG, JPEG, WebP, GIF, BMP and TIFF, and refuses each
//! other format. It reads the width and the height from the header, and it
//! refuses an image above `MAX_SIDE` on a side, above `MAX_PIXELS` or above
//! `MAX_BYTES` of pixel data before it decodes the pixels. It keeps the first
//! frame of an animated GIF, applies the EXIF rotation, and writes a PNG with
//! no ICC profile, no EXIF data and no data from after the image data of the
//! source.
//!
//! A long edge above `LONG_EDGE` becomes `LONG_EDGE`. While the PNG is above
//! `MAX_PNG_BYTES`, the long edge shrinks to 80 % in each step. Where the next
//! step falls below `MIN_LONG_EDGE`, the decoder refuses the image.
//!
//! On success the decoder exits with 0 and writes one JSON line, then the
//! PNG: `{"source_size":[W,H],"sent_size":[W,H]}`. The source size is the
//! size after the EXIF rotation. On a refusal it exits with `REFUSED` and
//! writes one JSON line on stderr, with the cause in `refused`.

use std::io::{self, Cursor, Read, Write};
use std::process::ExitCode;

use image::codecs::png::{CompressionType, FilterType as PngFilter, PngEncoder};
use image::error::ImageError;
use image::metadata::Orientation;
use image::{DynamicImage, ImageDecoder, ImageFormat, ImageReader, Limits};

/// The formats that the decoder reads.
const FORMATS: [ImageFormat; 6] = [
    ImageFormat::Png,
    ImageFormat::Jpeg,
    ImageFormat::WebP,
    ImageFormat::Gif,
    ImageFormat::Bmp,
    ImageFormat::Tiff,
];

/// The longest side of a source image, in pixels.
const MAX_SIDE: u32 = 16_384;

/// The most pixels of a source image.
const MAX_PIXELS: u64 = 50_000_000;

/// The most bytes of decoded pixel data: 50 megapixels at 8 bits for each of
/// four channels. An image with more bits for each channel has a lower pixel
/// limit, so that the decode stays inside the 512 MiB limit of the sandbox.
const MAX_BYTES: u64 = 200_000_000;

/// The longest edge of the PNG, in pixels.
const LONG_EDGE: u32 = 2_576;

/// The largest PNG, in bytes.
const MAX_PNG_BYTES: usize = 3_750_000;

/// The shortest long edge of a PNG that the shrink makes, in pixels.
const MIN_LONG_EDGE: u32 = 1_024;

/// The exit code of a refusal.
const REFUSED: u8 = 3;

/// Why the decoder refuses an image.
enum Refusal {
    /// The image is not in one of `FORMATS`.
    Format,
    /// The image is above `MAX_SIDE` on a side, above `MAX_PIXELS`, or above
    /// `MAX_BYTES` of pixel data.
    TooLarge { width: u32, height: u32 },
    /// The PNG stays above `MAX_PNG_BYTES` down to `MIN_LONG_EDGE`.
    TooDetailed,
    /// The image does not decode.
    Undecodable,
}

impl Refusal {
    fn json(&self) -> String {
        match self {
            Refusal::Format => r#"{"refused":"format"}"#.to_owned(),
            Refusal::TooLarge { width, height } => format!(
                r#"{{"refused":"too_large","width":{width},"height":{height},"max_side":{MAX_SIDE},"max_pixels":{MAX_PIXELS},"max_bytes":{MAX_BYTES}}}"#
            ),
            Refusal::TooDetailed => format!(
                r#"{{"refused":"too_detailed","max_png_bytes":{MAX_PNG_BYTES},"min_long_edge":{MIN_LONG_EDGE}}}"#
            ),
            Refusal::Undecodable => r#"{"refused":"undecodable"}"#.to_owned(),
        }
    }
}

impl From<ImageError> for Refusal {
    fn from(_: ImageError) -> Self {
        Refusal::Undecodable
    }
}

/// The PNG and the two sizes.
struct Converted {
    source_size: (u32, u32),
    sent_size: (u32, u32),
    png: Vec<u8>,
}

fn main() -> ExitCode {
    let result = read_stdin().and_then(decode).and_then(shrink);
    match result {
        Ok(converted) => {
            let (source_width, source_height) = converted.source_size;
            let (sent_width, sent_height) = converted.sent_size;
            let mut out = io::stdout().lock();
            let header = format!(
                "{{\"source_size\":[{source_width},{source_height}],\"sent_size\":[{sent_width},{sent_height}]}}\n"
            );
            match out
                .write_all(header.as_bytes())
                .and_then(|()| out.write_all(&converted.png))
                .and_then(|()| out.flush())
            {
                Ok(()) => ExitCode::SUCCESS,
                Err(_) => ExitCode::FAILURE,
            }
        }
        Err(refusal) => {
            eprintln!("{}", refusal.json());
            ExitCode::from(REFUSED)
        }
    }
}

fn read_stdin() -> Result<Vec<u8>, Refusal> {
    let mut data = Vec::new();
    io::stdin()
        .lock()
        .read_to_end(&mut data)
        .map_err(|_| Refusal::Undecodable)?;
    Ok(data)
}

/// The pixels of `data` and its EXIF orientation. The function takes `data`,
/// so that the source bytes are free before the shrink.
fn decode(data: Vec<u8>) -> Result<(DynamicImage, Orientation), Refusal> {
    let reader = ImageReader::new(Cursor::new(data))
        .with_guessed_format()
        .map_err(|_| Refusal::Undecodable)?;
    if !reader.format().is_some_and(|format| FORMATS.contains(&format)) {
        return Err(Refusal::Format);
    }
    let mut decoder = reader.into_decoder()?;
    let (width, height) = decoder.dimensions();
    if width > MAX_SIDE
        || height > MAX_SIDE
        || u64::from(width) * u64::from(height) > MAX_PIXELS
        || decoder.total_bytes() > MAX_BYTES
    {
        return Err(Refusal::TooLarge { width, height });
    }
    let mut limits = Limits::default();
    limits.max_image_width = Some(MAX_SIDE);
    limits.max_image_height = Some(MAX_SIDE);
    decoder.set_limits(limits)?;
    let orientation = decoder.orientation()?;
    Ok((DynamicImage::from_decoder(decoder)?, orientation))
}

/// The PNG of `image`, upright, at the largest long edge that the shrink
/// rules allow.
///
/// The shrink comes before the rotation, so that the decoder never holds a
/// second buffer of the full size. The size bound of each step is a square,
/// so the order does not change the size of the PNG.
fn shrink((image, orientation): (DynamicImage, Orientation)) -> Result<Converted, Refusal> {
    let (width, height) = (image.width(), image.height());
    let source_size = match orientation {
        Orientation::Rotate90
        | Orientation::Rotate270
        | Orientation::Rotate90FlipH
        | Orientation::Rotate270FlipH => (height, width),
        _ => (width, height),
    };
    let long = width.max(height);
    let mut edge = long.min(LONG_EDGE);
    loop {
        let mut sized = if edge == long {
            pixels(&image)
        } else {
            pixels(&image.thumbnail(edge, edge))
        };
        sized.apply_orientation(orientation);
        let png = encode(&sized)?;
        if png.len() <= MAX_PNG_BYTES {
            return Ok(Converted {
                source_size,
                sent_size: (sized.width(), sized.height()),
                png,
            });
        }
        edge = edge * 4 / 5;
        if edge < MIN_LONG_EDGE {
            return Err(Refusal::TooDetailed);
        }
    }
}

/// `image` with 8 bits for each channel: RGBA where it has alpha, else RGB.
fn pixels(image: &DynamicImage) -> DynamicImage {
    if image.color().has_alpha() {
        DynamicImage::ImageRgba8(image.to_rgba8())
    } else {
        DynamicImage::ImageRgb8(image.to_rgb8())
    }
}

/// The PNG of `image`, with no metadata chunk.
fn encode(image: &DynamicImage) -> Result<Vec<u8>, Refusal> {
    let mut png = Vec::new();
    let encoder =
        PngEncoder::new_with_quality(&mut png, CompressionType::Best, PngFilter::Adaptive);
    image.write_with_encoder(encoder)?;
    Ok(png)
}
