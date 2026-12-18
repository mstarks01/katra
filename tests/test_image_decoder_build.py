"""The build of the image decoder at the start of the app (ADR 0167)."""

from __future__ import annotations

import logging
import shutil
import subprocess

import pytest

from katra import images, install_paths
from katra.images import NO_CARGO, BuildFault, build_decoder
from tests.test_settings_save import App
from webapp import main
from webapp.cell import DECODER_NOT_BUILT, MODEL_READS_NO_IMAGE, images_off


@pytest.fixture
def no_cargo_on_path(monkeypatch, tmp_path):
    """A process whose PATH holds no cargo, with an empty rustup home."""
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setenv("CARGO_HOME", str(tmp_path / "cargo-home"))
    return tmp_path / "cargo-home"


@pytest.fixture
def built(monkeypatch, tmp_path):
    """A decoder path that a build writes."""
    decoder = tmp_path / "katra-image-decoder"
    monkeypatch.setattr(images, "DECODER", decoder)
    return decoder


class TestTheBuild:
    def test_no_cargo_is_the_reason(self, no_cargo_on_path, built):
        assert build_decoder() == NO_CARGO

    def test_rustup_s_cargo_runs_before_the_one_on_path(
        self, no_cargo_on_path, built, monkeypatch
    ):
        """Only rustup's cargo reads rust-toolchain.toml."""
        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        cargo = no_cargo_on_path / "bin" / "cargo"
        cargo.parent.mkdir(parents=True)
        cargo.touch()
        ran = []

        def build(argv, **kwargs):
            ran.append((argv, kwargs["cwd"]))
            built.touch()

        monkeypatch.setattr(subprocess, "run", build)

        assert build_decoder() is None
        assert ran == [
            (
                [str(cargo), "build", "--release", "--locked", "--bin", built.name],
                install_paths.DEFAULT_IMAGE_DECODER_DIR,
            )
        ]

    def test_a_failed_build_gives_its_first_error_line(
        self, no_cargo_on_path, built, monkeypatch
    ):
        stderr = (
            "   Compiling katra-image-decoder v0.1.0\n"
            "error[E0463]: can't find crate for `std`\n"
            "  = note: the `x86_64-unknown-linux-musl` target may not be installed\n"
            "error: could not compile `katra-image-decoder` due to 1 previous error\n"
        )

        def fail(argv, **kwargs):
            raise subprocess.CalledProcessError(101, argv, stderr=stderr)

        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        monkeypatch.setattr(subprocess, "run", fail)

        assert build_decoder() == BuildFault(
            "cargo build failed: error[E0463]: can't find crate for `std`", stderr
        )

    def test_a_timeout_says_so(self, no_cargo_on_path, built, monkeypatch):
        def slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        monkeypatch.setattr(subprocess, "run", slow)

        assert build_decoder().reason == "cargo build took longer than 900 seconds"

    def test_a_build_that_writes_no_decoder_says_so(
        self, no_cargo_on_path, built, monkeypatch
    ):
        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: None)

        assert build_decoder().reason == f"cargo build wrote no {built}"


class TestTheStart:
    @pytest.fixture
    def decoder(self, monkeypatch, tmp_path):
        decoder = tmp_path / "decoder"
        monkeypatch.setattr(main, "DECODER", decoder)
        return decoder

    def test_a_built_decoder_builds_again_and_logs_nothing(
        self, decoder, monkeypatch, caplog
    ):
        """Cargo builds only what changed, so a source that changed since the
        last build is built again."""
        decoder.touch()
        builds = []
        monkeypatch.setattr(main, "build_decoder", lambda: builds.append(1))

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        assert builds == [1]
        assert not caplog.records

    def test_a_built_decoder_and_no_cargo_log_nothing(
        self, decoder, monkeypatch, caplog
    ):
        """The container image holds a decoder and no cargo."""
        decoder.touch()
        monkeypatch.setattr(main, "build_decoder", lambda: NO_CARGO)

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        assert not caplog.records

    def test_a_failed_rebuild_keeps_the_decoder_and_says_why(
        self, decoder, monkeypatch, caplog
    ):
        decoder.touch()
        monkeypatch.setattr(
            main, "build_decoder", lambda: BuildFault("cargo build failed: x", "")
        )

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        [warning] = caplog.records
        assert "runs the decoder it has: cargo build failed: x" in warning.getMessage()

    def test_a_failed_build_warns_with_its_reason_and_the_app_starts(
        self, decoder, monkeypatch, caplog
    ):
        monkeypatch.setattr(main, "build_decoder", lambda: NO_CARGO)

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
        assert NO_CARGO.reason in warning.getMessage()


class TestThePages:
    def test_the_reason_names_each_cause(self):
        assert images_off(needs=(), decoder_built=True, model_reads=True) is None
        assert images_off(needs=(), decoder_built=False, model_reads=True).reason == (
            f"Image upload is off. {DECODER_NOT_BUILT}"
        )
        both = images_off(needs=(), decoder_built=False, model_reads=False).reason
        assert DECODER_NOT_BUILT in both
        assert MODEL_READS_NO_IMAGE in both

    def test_a_missing_decoder_turns_image_upload_off(self, monkeypatch, tmp_path):
        monkeypatch.setattr("webapp.cell.image_needs", lambda **_: ())
        decoder = tmp_path / "decoder"
        decoder.touch()
        monkeypatch.setattr("webapp.cell.DECODER", decoder)
        (tmp_path / "on").mkdir(mode=0o700)
        (tmp_path / "off").mkdir(mode=0o700)
        assert '"reads_images": true' in App(tmp_path / "on").client.get("/files").text

        decoder.unlink()
        page = App(tmp_path / "off").client.get("/files").text

        assert '"reads_images": false' in page
        assert DECODER_NOT_BUILT in page
        assert MODEL_READS_NO_IMAGE not in page
