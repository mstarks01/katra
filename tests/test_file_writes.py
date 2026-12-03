"""ADR 0155: a reader sees a whole file or no file, never a part of one."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest

from katra.config_files import create_private
from katra.file_writes import create_file, is_partial, partial_name, replace_file
from katra.objects import FilesystemObjectStore, object_key

KEY = object_key(
    "0b3c4f6e-1d2a-4b5c-8d7e-9f0a1b2c3d4e", f"job-{'b' * 32}", "sources.json"
)


def watch_fsync(monkeypatch, target: Path) -> list[tuple[str, bytes | None]]:
    """Record each ``fsync``: whether it flushes a file or a directory, and
    the bytes under ``target`` at that moment, or ``None`` where it has none."""
    seen: list[tuple[str, bytes | None]] = []
    fsync = os.fsync

    def recording(fd: int) -> None:
        kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
        seen.append((kind, target.read_bytes() if target.exists() else None))
        fsync(fd)

    monkeypatch.setattr(os, "fsync", recording)
    return seen


def entries(tmp_path: Path) -> list[str]:
    """The names in the directory that the test builds."""
    return sorted(path.name for path in tmp_path.iterdir())


class TestANewFile:
    def test_the_name_appears_only_after_the_bytes_are_on_disk(
        self, tmp_path, monkeypatch
    ):
        path = tmp_path / "katra" / "secret.key"
        seen = watch_fsync(monkeypatch, path)

        create_private(path, b"k" * 32)

        assert seen == [
            ("directory", None),
            ("file", None),
            ("directory", b"k" * 32),
        ]

    def test_an_object_appears_only_after_its_bytes_are_on_disk(
        self, tmp_path, monkeypatch
    ):
        root = tmp_path / "objects"
        root.mkdir(mode=0o700)
        seen = watch_fsync(monkeypatch, root.joinpath(*KEY.split("/")))

        asyncio.run(FilesystemObjectStore(root).put(KEY, b"[]"))

        assert seen == [
            ("directory", None),
            ("directory", None),
            ("file", None),
            ("directory", b"[]"),
        ]

    def test_a_folder_that_exists_still_gets_the_fsync_of_its_parent(
        self, tmp_path, monkeypatch
    ):
        """Another put can have made the folder and not yet called ``fsync``."""
        root = tmp_path / "objects"
        root.mkdir(mode=0o700)
        store = FilesystemObjectStore(root)
        asyncio.run(store.put(KEY, b"[]"))
        other = KEY.replace("sources.json", "report.json")
        seen = watch_fsync(monkeypatch, root.joinpath(*other.split("/")))

        asyncio.run(store.put(other, b"{}"))

        assert seen == [
            ("directory", None),
            ("directory", None),
            ("file", None),
            ("directory", b"{}"),
        ]

    def test_it_never_replaces_a_file_and_leaves_no_partial_file(self, tmp_path):
        create_private(tmp_path / "key", b"first")

        with pytest.raises(FileExistsError):
            create_private(tmp_path / "key", b"second")

        assert (tmp_path / "key").read_bytes() == b"first"
        assert entries(tmp_path) == ["key"]

    def test_it_never_writes_through_a_symbolic_link(self, tmp_path):
        target = tmp_path / "target"
        target.write_bytes(b"kept")
        (tmp_path / "key").symlink_to(target)

        with pytest.raises(FileExistsError):
            create_private(tmp_path / "key", b"new")

        assert target.read_bytes() == b"kept"
        assert entries(tmp_path) == ["key", "target"]

    def test_a_failed_link_leaves_no_file(self, tmp_path, monkeypatch):
        def refused(*_, **__):
            raise PermissionError("the filesystem refuses a hard link")

        monkeypatch.setattr(os, "link", refused)
        directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(PermissionError):
                create_file(directory, "key", b"k")
        finally:
            os.close(directory)

        assert entries(tmp_path) == []

    def test_a_failed_write_leaves_no_file(self, tmp_path, monkeypatch):
        fsync = os.fsync

        def failing_on_a_file(fd: int) -> None:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(28, "No space left on device")
            fsync(fd)

        monkeypatch.setattr(os, "fsync", failing_on_a_file)

        with pytest.raises(OSError, match="No space left"):
            create_private(tmp_path / "key", b"k")

        assert entries(tmp_path) == []


class TestAReplacedFile:
    def test_the_new_bytes_appear_whole_after_they_are_on_disk(
        self, tmp_path, monkeypatch
    ):
        path = tmp_path / "out.json"
        path.write_bytes(b"old")
        seen = watch_fsync(monkeypatch, path)

        replace_file(path, b"new")

        assert seen == [("file", b"old"), ("directory", b"new")]
        assert entries(tmp_path) == ["out.json"]

    def test_it_keeps_the_mode_of_the_file_it_replaces(self, tmp_path):
        path = tmp_path / "out.json"
        path.write_bytes(b"old")
        path.chmod(0o640)

        replace_file(path, b"new")

        assert stat.S_IMODE(path.stat().st_mode) == 0o640

    def test_a_new_file_is_private(self, tmp_path):
        replace_file(tmp_path / "out.json", b"new")

        assert stat.S_IMODE((tmp_path / "out.json").stat().st_mode) == 0o600

    def test_it_replaces_a_symbolic_link_and_leaves_its_target(self, tmp_path):
        target = tmp_path / "target"
        target.write_bytes(b"kept")
        (tmp_path / "out.json").symlink_to(target)

        replace_file(tmp_path / "out.json", b"new")

        assert target.read_bytes() == b"kept"
        assert not (tmp_path / "out.json").is_symlink()
        assert (tmp_path / "out.json").read_bytes() == b"new"
        assert stat.S_IMODE((tmp_path / "out.json").stat().st_mode) == 0o600


def test_each_partial_name_has_the_partial_form():
    name = partial_name("report.json")
    assert is_partial(name)
    assert name != partial_name("report.json")
    assert not is_partial("report.json")
