"""The build of the image decoder at the start of the app (ADR 0166)."""

from __future__ import annotations

import logging
import shutil
import subprocess

import pytest

from katra import images
from katra.images import BUILD_HINT, build_decoder
from tests.test_settings_save import App
from webapp import main
from webapp.image_files import NO_DECODER_BUILT, NO_IMAGES, images_off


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
        assert build_decoder() == "cargo is not installed"

    def test_rustup_s_cargo_runs_where_path_has_none(
        self, no_cargo_on_path, built, monkeypatch
    ):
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
                images.DEFAULT_IMAGE_DECODER_DIR,
            )
        ]

    def test_a_failed_build_gives_its_last_line(self, built, monkeypatch):
        def fail(argv, **kwargs):
            raise subprocess.CalledProcessError(
                101, argv, stderr="Compiling\nerror: no musl target\n"
            )

        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        monkeypatch.setattr(subprocess, "run", fail)

        assert build_decoder() == "cargo build failed: error: no musl target"

    def test_a_build_that_writes_no_decoder_says_so(self, built, monkeypatch):
        monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/cargo")
        monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: None)

        assert build_decoder() == f"cargo build wrote no {built}"


class TestTheStart:
    def test_a_built_decoder_builds_nothing(self, monkeypatch, tmp_path, caplog):
        decoder = tmp_path / "decoder"
        decoder.touch()
        monkeypatch.setattr(main, "DECODER", decoder)
        monkeypatch.setattr(main, "build_decoder", pytest.fail)

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        assert not caplog.records

    def test_a_failed_build_warns_with_the_fix_and_the_app_starts(
        self, monkeypatch, tmp_path, caplog
    ):
        monkeypatch.setattr(main, "DECODER", tmp_path / "missing")
        monkeypatch.setattr(main, "build_decoder", lambda: "cargo is not installed")

        with caplog.at_level(logging.INFO, logger="webapp"):
            main.prepare_image_decoder()

        [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
        assert "cargo is not installed" in warning.getMessage()
        assert BUILD_HINT in warning.getMessage()


class TestThePages:
    def test_the_reason_names_the_decoder_where_it_is_missing(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr("webapp.image_files.DECODER", tmp_path / "missing")
        assert images_off() == NO_DECODER_BUILT
        decoder = tmp_path / "decoder"
        decoder.touch()
        monkeypatch.setattr("webapp.image_files.DECODER", decoder)
        assert images_off() == NO_IMAGES

    def test_a_missing_decoder_turns_image_upload_off(self, monkeypatch, tmp_path):
        decoder = tmp_path / "decoder"
        decoder.touch()
        monkeypatch.setattr("webapp.cell.DECODER", decoder)
        monkeypatch.setattr("webapp.image_files.DECODER", decoder)
        (tmp_path / "on").mkdir(mode=0o700)
        (tmp_path / "off").mkdir(mode=0o700)
        assert '"reads_images": true' in App(tmp_path / "on").client.get("/files").text

        decoder.unlink()
        page = App(tmp_path / "off").client.get("/files").text

        assert '"reads_images": false' in page
        assert NO_DECODER_BUILT in page
