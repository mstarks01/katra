"""The listed paths of the image, and the checks that run inside it (ADR 0161).

The image job of CI runs :mod:`tests.image_checks` in the built image. These
tests hold :mod:`image_cuts`, the one reader of the table, to each shape of a
table entry, hold the check of the listed paths to its result, and run each
run-time check on the installed packages of the suite, so a check that breaks
fails here before it fails in the image job.
"""

from __future__ import annotations

import re
import sysconfig
from pathlib import Path

import pytest

from image_cuts import delete_cuts, installed_cuts
from tests import image_checks

#: A table with each shape of an entry: a file, a folder, and a folder with
#: kept folders in it.
_CUTS = {
    "pkg/native.so": "a file",
    "tool": "a folder",
    "sdk/data": {"reason": "the models", "keep": {"s3": "kept", "sts": "kept"}},
}


def _install(site, *paths):
    """Make each path under ``site``: a folder, or a file where it has a dot."""
    for path in paths:
        target = site / path
        if "." in target.name:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"")
        else:
            target.mkdir(parents=True, exist_ok=True)


def test_a_keep_entry_lists_each_folder_that_it_does_not_keep(tmp_path):
    """A table entry lists each folder in its folder except the kept names,
    and the files of that folder stay."""
    _install(
        tmp_path,
        "pkg/native.so",
        "tool",
        "sdk/data/s3",
        "sdk/data/sts",
        "sdk/data/ec2",
        "sdk/data/new-service",
        "sdk/data/endpoints.json",
    )

    assert installed_cuts(tmp_path, _CUTS) == [
        tmp_path / "pkg/native.so",
        tmp_path / "tool",
        tmp_path / "sdk/data/ec2",
        tmp_path / "sdk/data/new-service",
    ]


@pytest.mark.parametrize(
    ("installed", "missing"),
    [((), "sdk/data"), (("sdk/data/s3",), "sdk/data/sts")],
)
def test_a_kept_folder_that_is_not_installed_stops_the_cut(
    tmp_path, installed, missing
):
    _install(tmp_path, *installed)

    with pytest.raises(FileNotFoundError, match=re.escape(missing)):
        installed_cuts(tmp_path, _CUTS)


@pytest.mark.parametrize(
    "value",
    [
        3,
        ["a reason"],
        {"reason": "the models"},
        {"keep": {"s3": "kept"}},
        {"reason": "the models", "keep": ["s3"]},
        {"reason": "the models", "keep": {"s3": "kept"}, "extra": "x"},
        {"reason": " ", "keep": {"s3": "kept"}},
        {"reason": "the models", "keep": {"s3": 3}},
        {"reason": "the models", "keep": {"s3": ""}},
        "",
    ],
)
def test_a_value_of_another_shape_stops_the_cut(tmp_path, value):
    with pytest.raises(ValueError, match="sdk/data"):
        installed_cuts(tmp_path, {"sdk/data": value})


def test_the_build_deletes_each_listed_path_and_keeps_the_rest(tmp_path):
    _install(
        tmp_path,
        "pkg/native.so",
        "pkg/kept.py",
        "tool/inner",
        "sdk/data/s3",
        "sdk/data/sts",
        "sdk/data/ec2",
        "sdk/data/endpoints.json",
    )

    delete_cuts(tmp_path, _CUTS)

    assert sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    ) == [
        "pkg",
        "pkg/kept.py",
        "sdk",
        "sdk/data",
        "sdk/data/endpoints.json",
        "sdk/data/s3",
        "sdk/data/sts",
    ]


@pytest.mark.parametrize("cuts", [_CUTS, {}])
def test_a_listed_path_that_is_not_installed_stops_the_build(tmp_path, cuts):
    """A key with a reason that names no installed path, or a table with no
    installed listed path, stops the build, and the build deletes nothing."""
    _install(tmp_path, "tool", "sdk/data/s3", "sdk/data/sts", "sdk/data/ec2")

    with pytest.raises(FileNotFoundError):
        delete_cuts(tmp_path, cuts)
    assert (tmp_path / "sdk/data/ec2").is_dir()


def test_a_listed_path_that_is_still_installed_fails_the_check(tmp_path, monkeypatch):
    """The image check names each listed path that is still installed, and
    passes when no listed path is."""
    monkeypatch.setattr(sysconfig, "get_path", lambda name: tmp_path)
    monkeypatch.setattr(image_checks, "listed_paths", lambda: _CUTS)
    _install(tmp_path, "sdk/data/s3", "sdk/data/sts", "sdk/data/ec2")

    with pytest.raises(image_checks.ImageCheckFailed, match="sdk/data/ec2"):
        image_checks.check_that_no_listed_path_is_installed()
    (tmp_path / "sdk/data/ec2").rmdir()
    image_checks.check_that_no_listed_path_is_installed()


def test_the_table_has_the_shape_that_the_build_reads():
    """Each entry of the table states its reasons, and each kept folder is
    installed in the packages of the suite."""
    site = Path(sysconfig.get_path("purelib"))

    assert installed_cuts(site, image_checks.listed_paths())


@pytest.mark.parametrize("name", list(image_checks.RUN_TIME_CHECKS))
def test_each_run_time_check_passes_on_the_installed_packages(name):
    image_checks.RUN_TIME_CHECKS[name]()
