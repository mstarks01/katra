//! The maker of the test images of `tests/test_image_decoder.py`, for the
//! tests only. The image holds no maker.
//!
//! `test_images <format> <width> <height> <pattern>` writes one image on
//! stdout. The format is `png`, `jpeg`, `webp`, `gif`, `bmp` or `tiff`. The
//! pattern is `halves` (the left half red, the right half blue), `noise`
//! (random RGBA pixels from a fixed seed) or `frames` (a GIF of a red frame,
//! then a blue frame).

use std::io::{self, Cursor, Write};

use image::codecs::gif::GifEncoder;
use image::{DynamicImage, Frame, ImageFormat, Rgba, RgbaImage};

const RED: Rgba<u8> = Rgba([255, 0, 0, 255]);
const BLUE: Rgba<u8> = Rgba([0, 0, 255, 255]);

fn halves(width: u32, height: u32) -> RgbaImage {
    RgbaImage::from_fn(width, height, |x, _| if x < width / 2 { RED } else { BLUE })
}

fn noise(width: u32, height: u32) -> RgbaImage {
    let mut state: u64 = 0x9E37_79B9_7F4A_7C15;
    RgbaImage::from_fn(width, height, |_, _| {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        Rgba(state.to_le_bytes()[..4].try_into().expect("four bytes"))
    })
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let format = match args[1].as_str() {
        "png" => ImageFormat::Png,
        "jpeg" => ImageFormat::Jpeg,
        "webp" => ImageFormat::WebP,
        "gif" => ImageFormat::Gif,
        "bmp" => ImageFormat::Bmp,
        "tiff" => ImageFormat::Tiff,
        other => panic!("no format {other}"),
    };
    let width: u32 = args[2].parse().expect("a width");
    let height: u32 = args[3].parse().expect("a height");
    let mut out = Cursor::new(Vec::new());
    match args[4].as_str() {
        "frames" => {
            let frames = [RED, BLUE]
                .map(|color| Frame::new(RgbaImage::from_pixel(width, height, color)));
            GifEncoder::new(&mut out)
                .encode_frames(frames)
                .expect("a GIF");
        }
        pattern => {
            let pixels = match pattern {
                "halves" => halves(width, height),
                "noise" => noise(width, height),
                other => panic!("no pattern {other}"),
            };
            let image = match format {
                ImageFormat::Jpeg => DynamicImage::ImageRgb8(DynamicImage::ImageRgba8(pixels).to_rgb8()),
                _ => DynamicImage::ImageRgba8(pixels),
            };
            image.write_to(&mut out, format).expect("an image");
        }
    }
    io::stdout().write_all(out.get_ref()).expect("stdout");
}
