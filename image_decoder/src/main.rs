//! The image decoder of the service (#2589).
//!
//! The decoder reads one image on stdin and writes a PNG on stdout. It opens
//! no file: `katra.images.decode_image` runs it under the seccomp launcher of
//! ADR 0165, whose filter for the decoder lets through only the calls that
//! the decoder makes. Its first argument is the memory budget in bytes: the
//! limit of its address space in the launcher.
//!
//! The decoder reads PNG, JPEG, WebP, GIF, BMP and TIFF, and refuses each
//! other format. It reads the width and the height from the header, and it
//! refuses an image above `MAX_SIDE` on a side, above `MAX_PIXELS` or above
//! `MAX_BYTES` of pixel data, or whose decode does not fit in the memory
//! budget, before it decodes the pixels. It keeps the first
//! frame of an animated GIF, applies the EXIF rotation, and writes a PNG with
//! no ICC profile, no EXIF data and no data from after the image data of the
//! source.
//!
//! A long edge above `LONG_EDGE` becomes `LONG_EDGE`. While the PNG is above
//! `MAX_PNG_BYTES`, the long edge shrinks to 80 % in each step. Where the next
//! step falls below `MIN_LONG_EDGE`, the decoder refuses the image, and names
//! the long edge of the last PNG that it made.
//!
//! Its first step puts on a second filter that refuses each `execveat`, so
//! after its start it can run no other program.
//!
//! A second argument asks for a square icon of that side in pixels, from 1 to
//! `MAX_ICON_SIDE`. The decoder then fits the upright image inside the square,
//! keeps its ratio, and centres it on transparent pixels. It applies no
//! shrink by bytes: an icon PNG is small.
//!
//! On success the decoder exits with 0 and writes one JSON line, then the
//! PNG: `{"source_size":[W,H],"sent_size":[W,H]}`. The source size is the
//! size after the EXIF rotation, and the sent size of an icon is the square.
//! On a refusal it exits with `REFUSED` and writes one JSON line on stderr,
//! with the cause in `refused`.

mod lockdown;

use std::io::{self, Cursor, Read, Write};
use std::process::ExitCode;

use image::codecs::png::{CompressionType, FilterType as PngFilter, PngEncoder};
use image::error::ImageError;
use image::imageops::{self, FilterType};
use image::metadata::Orientation;
use image::{DynamicImage, ImageDecoder, ImageFormat, ImageReader, Limits, RgbaImage};

/// The formats that the decoder reads, and the copies of the pixel data that
/// the decoder of each format can hold at its peak, measured at 50
/// megapixels. A PNG of 200 MB peaks at 392 MB, one copy. A TIFF of 200 MB
/// peaks at 587 MB: the TIFF decoder holds a second copy. A GIF frame inside
/// a larger canvas is a second copy (440 MB). A progressive JPEG holds its
/// coefficients beside the output, about two more copies (441 MB).
const PIXEL_COPIES: [(ImageFormat, u64); 6] = [
    (ImageFormat::Png, 1),
    (ImageFormat::Jpeg, 3),
    (ImageFormat::WebP, 1),
    (ImageFormat::Gif, 2),
    (ImageFormat::Bmp, 1),
    (ImageFormat::Tiff, 2),
];

/// The longest side of a source image, in pixels.
const MAX_SIDE: u32 = 16_384;

/// The most pixels of a source image.
const MAX_PIXELS: u64 = 50_000_000;

/// The most bytes of decoded pixel data: 50 megapixels at 8 bits for each of
/// four channels. An image with more bits for each channel has a lower pixel
/// limit.
const MAX_BYTES: u64 = 200_000_000;

/// The memory that the decoder keeps free of the source and its pixels: the
/// runtime, the shrink and the PNG encoder.
const RESERVE_BYTES: u64 = 64 * 1024 * 1024;

/// The longest edge of the PNG, in pixels.
const LONG_EDGE: u32 = 2_576;

/// The largest PNG, in bytes.
const MAX_PNG_BYTES: usize = 3_750_000;

/// The shortest long edge of a PNG that the shrink makes, in pixels.
const MIN_LONG_EDGE: u32 = 1_024;

/// The longest side of a square icon, in pixels.
const MAX_ICON_SIDE: u32 = 512;

/// The exit code of a decoder that cannot put on its second filter:
/// `FAULT_EXIT` of `katra.sandbox`, the code of a sandbox that cannot start.
const FAULT_EXIT: u8 = 125;

/// The exit code of a refusal.
const REFUSED: u8 = 3;

/// Why the decoder refuses an image.
enum Refusal {
    /// The image is not in a format of `PIXEL_COPIES`.
    Format,
    /// The image is above `MAX_SIDE` on a side, above `MAX_PIXELS`, or above
    /// `MAX_BYTES` of pixel data, or its decode does not fit in the budget.
    TooLarge { width: u32, height: u32, budget: u64 },
    /// The PNG stays above `MAX_PNG_BYTES` down to `MIN_LONG_EDGE`, and
    /// `long_edge` is the long edge of the last PNG.
    TooDetailed { long_edge: u32 },
    /// The image does not decode.
    Undecodable,
}

impl Refusal {
    fn json(&self) -> String {
        match self {
            Refusal::Format => r#"{"refused":"format"}"#.to_owned(),
            Refusal::TooLarge { width, height, budget } => format!(
                r#"{{"refused":"too_large","width":{width},"height":{height},"max_side":{MAX_SIDE},"max_pixels":{MAX_PIXELS},"max_bytes":{MAX_BYTES},"max_memory":{budget}}}"#
            ),
            Refusal::TooDetailed { long_edge } => format!(
                r#"{{"refused":"too_detailed","max_png_bytes":{MAX_PNG_BYTES},"long_edge":{long_edge}}}"#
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
    if let Err(error) = lockdown::refuse_exec() {
        eprintln!("the decoder cannot put on its filter: {error}");
        return ExitCode::from(FAULT_EXIT);
    }
    let budget: u64 = std::env::args()
        .nth(1)
        .and_then(|value| value.parse().ok())
        .expect("the memory budget in bytes as the first argument");
    let square: Option<u32> = std::env::args().nth(2).map(|value| {
        value
            .parse()
            .ok()
            .filter(|side| (1..=MAX_ICON_SIDE).contains(side))
            .expect("the side of the icon in pixels as the second argument")
    });
    let result = read_stdin()
        .and_then(|data| decode(data, budget))
        .and_then(|decoded| match square {
            Some(side) => icon(decoded, side),
            None => shrink(decoded),
        });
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
    // The read doubles the buffer as it grows, so the buffer can hold twice
    // the source. The memory budget counts the source once.
    data.shrink_to_fit();
    Ok(data)
}

/// The pixels of `data` and its EXIF orientation. The function takes `data`,
/// so that the source bytes are free before the shrink.
///
/// The decode holds the source and the copies of the pixel data that
/// `PIXEL_COPIES` gives for its format. The decode fits in `budget` where
/// these and `RESERVE_BYTES` fit.
fn decode(data: Vec<u8>, budget: u64) -> Result<(DynamicImage, Orientation), Refusal> {
    let source_bytes = data.len() as u64;
    let reader = ImageReader::new(Cursor::new(data))
        .with_guessed_format()
        .map_err(|_| Refusal::Undecodable)?;
    let Some(copies) = PIXEL_COPIES
        .iter()
        .find(|(format, _)| reader.format() == Some(*format))
        .map(|(_, copies)| *copies)
    else {
        return Err(Refusal::Format);
    };
    let mut decoder = reader.into_decoder()?;
    let (width, height) = decoder.dimensions();
    if width > MAX_SIDE
        || height > MAX_SIDE
        || u64::from(width) * u64::from(height) > MAX_PIXELS
        || decoder.total_bytes() > MAX_BYTES
        || source_bytes + copies * decoder.total_bytes() + RESERVE_BYTES > budget
    {
        return Err(Refusal::TooLarge {
            width,
            height,
            budget,
        });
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
    let source_size = upright_size(&image, orientation);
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
        let next = edge * 4 / 5;
        if next < MIN_LONG_EDGE {
            return Err(Refusal::TooDetailed {
                long_edge: sized.width().max(sized.height()),
            });
        }
        edge = next;
    }
}

/// The width and the height of `image` after the rotation of `orientation`.
fn upright_size(image: &DynamicImage, orientation: Orientation) -> (u32, u32) {
    let (width, height) = (image.width(), image.height());
    match orientation {
        Orientation::Rotate90
        | Orientation::Rotate270
        | Orientation::Rotate90FlipH
        | Orientation::Rotate270FlipH => (height, width),
        _ => (width, height),
    }
}

/// The PNG of a square of `side` pixels that holds `image`, upright, at the
/// largest size that fits with its ratio, centred on transparent pixels.
///
/// The fit comes before the rotation, as in `shrink`: the bound is a square,
/// so the order does not change the size.
fn icon(
    (image, orientation): (DynamicImage, Orientation),
    side: u32,
) -> Result<Converted, Refusal> {
    let source_size = upright_size(&image, orientation);
    let fitted = image.resize(side, side, FilterType::Lanczos3).to_rgba8();
    let mut fitted = DynamicImage::ImageRgba8(fitted);
    fitted.apply_orientation(orientation);
    let mut square = RgbaImage::new(side, side);
    let left = (side - fitted.width()) / 2;
    let top = (side - fitted.height()) / 2;
    imageops::overlay(&mut square, &fitted, i64::from(left), i64::from(top));
    Ok(Converted {
        source_size,
        sent_size: (side, side),
        png: encode(&DynamicImage::ImageRgba8(square))?,
    })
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
