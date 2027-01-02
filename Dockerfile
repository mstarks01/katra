# The container image of the web app (ADR 0141).
#
# tests/test_container_image.py holds the stages and the layers of this file
# to a fixed list. The final stage has seven layers: the base image, the system
# packages, the Node runtime, the Python dependencies, the diagram reader's
# bundle, the two Rust programs and the application code. A change to the code
# rebuilds only the last layer. The build stages install the locked
# dependencies. The final stage installs nothing and copies only the result of
# the build stages.

# The diagram reader as one bundle (ADR 0121, ADR 0160). npm checks each
# locked package against the hash in the lock file, and no package runs an
# install script. `npm run build` writes dist/: the bundle, its licence
# notices and the file that jsdom resolves beside it. npm writes a CycloneDX
# SBOM of the locked production packages into dist/ too.
FROM node:22.23.5-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS node
WORKDIR /reader
COPY diagram_reader/package.json diagram_reader/package-lock.json ./
RUN npm ci --ignore-scripts && npm cache clean --force
COPY diagram_reader/build.mjs diagram_reader/elk-stub.mjs diagram_reader/read.mjs ./
RUN npm run build \
    && npm sbom --sbom-format cyclonedx --omit dev > dist/sbom.cdx.json

# The two Rust programs, each a static binary: the image decoder (#2589), with
# the PNG, JPEG, WebP, GIF and BMP decoders only, and the rule engine
# (ADR 0187). Each rust-toolchain.toml pins the same Rust release, and the one of
# the decoder adds the static musl target. Cargo checks each locked crate against
# the hash in Cargo.lock. A static binary holds the code of its crates, of the
# Rust standard library and of musl libc, so the stage puts the licence files of
# each fetched crate and the copyright file of the Rust standard library, which
# covers musl, in /out/rust_licences/.
FROM rust:1.100.1-slim-bookworm@sha256:e7e97f5b70b6b2ddad4aa07a235d2cf56863618ea254483aebf9e93fbac6f3bc AS rust
WORKDIR /rust/image_decoder
COPY image_decoder/Cargo.toml image_decoder/Cargo.lock image_decoder/rust-toolchain.toml ./
COPY image_decoder/.cargo/config.toml .cargo/
COPY image_decoder/src/main.rs image_decoder/src/lockdown.rs src/
RUN cargo build --release --locked --bin katra-image-decoder \
    && install -D -t /out/image_decoder/target/x86_64-unknown-linux-musl/release \
        target/x86_64-unknown-linux-musl/release/katra-image-decoder
WORKDIR /rust/rule_engine
COPY rule_engine/Cargo.toml rule_engine/Cargo.lock rule_engine/rust-toolchain.toml ./
COPY rule_engine/.cargo/config.toml .cargo/
COPY rule_engine/src/main.rs rule_engine/src/allow.rs rule_engine/src/memory.rs src/
RUN cargo build --release --locked --target x86_64-unknown-linux-musl \
    && install -D -t /out/rule_engine/target/release \
        target/x86_64-unknown-linux-musl/release/katra-rule-engine \
    && mkdir -p /out/rust_licences/rust-std \
    && cp -r "$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html" \
        "$(rustc --print sysroot)/share/doc/rust/licenses" /out/rust_licences/rust-std/ \
    && cd "$CARGO_HOME/registry/src" \
    && find . -mindepth 3 -maxdepth 3 -iname 'licen[cs]e*' -exec cp --parents {} /out/rust_licences/ \;

# The locked Python dependencies of the web app: the `web` group, and each
# extra that KATRA_EXTRAS names, separated by spaces: `bedrock` for the
# Bedrock vendor, `aws` for the S3 object store, `gcs` for the GCS object
# store, `gcp` for the Cloud SQL IAM token. uv refuses a name that
# pyproject.toml does not define.
# The empty directories and files let the build backend record the `katra`
# distribution, whose version the execution identity reads. They are the
# package directory and the `force-include` paths of pyproject.toml. The code
# comes into the final stage in the last layer.
# Then src/image_cuts.py deletes each listed path of `[tool.katra.image-cuts]`
# in pyproject.toml: package files that the app does not load (ADR 0161). It
# stops the build when a listed path or a kept folder does not exist.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS python-deps
COPY --from=ghcr.io/astral-sh/uv:0.11.29@sha256:eb2843a1e56fd9e30c7276ce1a52cba86e64c7b385f5e3279a0e08e02dd058fc /uv /usr/local/bin/uv
ARG KATRA_EXTRAS=""
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock LICENSE LICENSE-CC-BY-SA-4.0.txt NOTICE src/image_cuts.py ./
RUN mkdir -p src/katra config diagram_reader domains frameworks prompts rule_engine/.cargo rule_engine/src \
    && touch diagram_reader/build.mjs diagram_reader/elk-stub.mjs \
        diagram_reader/package-lock.json diagram_reader/package.json diagram_reader/read.mjs \
        rule_engine/.cargo/config.toml rule_engine/Cargo.toml rule_engine/Cargo.lock \
        rule_engine/rust-toolchain.toml \
        rule_engine/src/main.rs rule_engine/src/allow.rs rule_engine/src/memory.rs \
    && for extra in $KATRA_EXTRAS; do set -- "$@" --extra "$extra"; done \
    && uv sync --frozen --no-cache --no-default-groups --group web "$@" \
    && .venv/bin/python image_cuts.py

# The image. The base image already holds libstdc++6 and libgcc-s1, which the
# Node runtime needs, so this layer installs no package. It makes the user of
# the app and the two directories that keep its state: the settings directory
# and the data directory of the job store. The user owns each directory under
# its home on the path to them.
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
RUN groupadd --system --gid 10001 katra \
    && useradd --system --uid 10001 --gid katra --create-home --home-dir /home/katra --shell /usr/sbin/nologin katra \
    && install -d -m 0700 -o katra -g katra /home/katra/.config /home/katra/.config/katra \
        /home/katra/.local /home/katra/.local/share /home/katra/.local/share/katra
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=python-deps /app/.venv /app/.venv
COPY --from=node /reader/dist /app/diagram_reader/dist
COPY --from=rust /out /app
COPY . /app

# The image listens on each address of the container and keeps the default
# Public Origin, http://localhost:8000. Publish the port on the host's
# loopback only: docker run -p 127.0.0.1:8000:8000 (ADR 0141).
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KATRA_BIND=0.0.0.0
WORKDIR /app
USER katra
EXPOSE 8000
# The exec form makes Python the first process, so SIGTERM reaches the server
# and stops it.
CMD ["python", "-m", "webapp.main"]
