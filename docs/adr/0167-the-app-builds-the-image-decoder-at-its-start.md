# 167. The app builds the image decoder at its start

- **Status**: accepted
- **Date**: 2026-12-07
- **Effort**: PR "Build the image decoder at the start of the app, and say why
  images are off"
- **Relates to**: [ADR 0122](0122-the-first-run-app-installs-the-diagram-reader.md), whose
  start-time install of the diagram reader this follows;
  [ADR 0164](0164-a-reading-is-a-row-in-both-uploads.md), whose image uploads
  need the decoder

## Context

The service decodes each uploaded image with a static Rust program in
`image_decoder/`. The container image and CI build it with
`cargo build --release --locked`. A local install did not build it. The image
pages then offered image upload, and each upload failed with a 503 that told
the person to ask the operator. A `git pull` that changed the decoder's source
also left the old binary in place.

## Decision

**The app builds the decoder at its start, where cargo is installed.** It runs
`cargo build --release --locked --bin katra-image-decoder` in `image_decoder/`
before it serves, as it installs the diagram reader. Cargo builds only what
changed, so the build is quick where the decoder is up to date, and a changed
source is built again. The build checks each crate against `Cargo.lock`. It
waits at most 900 seconds. The app uses rustup's cargo in `$CARGO_HOME/bin`
first, else the cargo on `PATH`: only rustup's cargo reads
`rust-toolchain.toml`.

**The app installs no Rust.** That would download and run an installer at a
start. Where no cargo is installed and no decoder is built, the app starts with
image upload off, and the warning names the fix: install Rust with rustup. A
distribution's cargo package does not read `image_decoder/rust-toolchain.toml`,
so it lacks the pinned release and the musl target, and the warning says so.

**The cell carries why image upload is off.** The cell holds the image model or
`ImagesOff`, which names each cause: the decoder is not built, the model reads
no image, or both. The image pages and each image route read that one value.

## Consequences

- A first start with rustup installs the pinned Rust release and fetches the
  crates, so it needs a network connection and can take minutes.
- A start where the decoder exists and a rebuild fails keeps the decoder it has
  and logs the reason.
- A decoder that is built after the start turns image upload on at the next
  save of the settings or the next start, as the cell is built then.
- An install with a decoder and no cargo, such as the container image, builds
  nothing and logs nothing.
