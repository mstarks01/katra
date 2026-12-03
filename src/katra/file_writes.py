"""The one way that the service writes a named file (ADR 0155).

A reader sees a whole file or no file, never a part of one. Each write puts
the bytes in a partial file in the directory of the target, calls ``fsync``
on it, and then gives the bytes the target name in one step. Then it calls
``fsync`` on the directory, so the name stays after a power loss.

A partial file has mode ``0600``, or the mode of the regular file that
:func:`replace_file` replaces. It has a name that :func:`is_partial` matches,
and the directory of the target, because a link or a rename is one step only
inside one filesystem. A process that stops between the write and the last
step leaves a partial file and never a part of the target. Each directory
that a write needs gets ``fsync`` on its parent (:func:`make_directory`), so a
file in it stays after a power loss.
``tests/test_file_write_lints.py`` holds each other write of a named file
in ``src`` and ``webapp`` to this module.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import stat
from pathlib import Path

_PARTIAL = re.compile(r"\..+\.[0-9a-f]{16}\.partial")


def partial_name(name: str) -> str:
    """A new partial name for the target ``name``."""
    return f".{name}.{secrets.token_hex(8)}.partial"


def is_partial(name: str) -> bool:
    """Whether the file name ``name`` has the form that :func:`partial_name`
    gives.

    **The one reader of the partial form.** The orphan sweep reads it to
    delete a partial file that a stopped process left.
    """
    return _PARTIAL.fullmatch(name) is not None


def create_file(directory: int, name: str, data: bytes) -> None:
    """Make the file ``name`` with ``data`` and mode ``0600`` in the open
    directory ``directory``, or raise :class:`FileExistsError` where any
    entry has that name.

    ``os.link`` gives the partial file the name, and it never replaces an
    entry, so the first writer of a name wins. A failure removes the partial
    file. A failure of the ``fsync`` on the directory keeps the whole file,
    because a reader can already hold it.
    """
    partial = _write_partial(directory, name, data, 0o600)
    try:
        os.link(
            partial,
            name,
            src_dir_fd=directory,
            dst_dir_fd=directory,
            follow_symlinks=False,
        )
    finally:
        os.unlink(partial, dir_fd=directory)
    os.fsync(directory)


def make_directory(parent: int, name: str) -> None:
    """Make the directory ``name`` with mode ``0700`` in the open directory
    ``parent`` where it is missing, and call ``fsync`` on ``parent``.

    The ``fsync`` runs also where the directory exists, because another
    writer can have made it and not yet called ``fsync``.
    """
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=parent)
    os.fsync(parent)


def replace_file(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path``, in place of each entry with that name.

    The file keeps the mode of the regular file that it replaces. A new file,
    and a file in place of any other entry, has mode ``0600``. A symbolic
    link at ``path`` is replaced, and its target stays untouched.
    """
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            held = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            mode = 0o600
        else:
            mode = stat.S_IMODE(held.st_mode) if stat.S_ISREG(held.st_mode) else 0o600
        partial = _write_partial(directory, path.name, data, mode)
        try:
            os.replace(partial, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(partial, dir_fd=directory)
            raise
        os.fsync(directory)
    finally:
        os.close(directory)


def _write_partial(directory: int, name: str, data: bytes, mode: int) -> str:
    """A new partial file for ``name`` in ``directory`` that holds ``data``
    on the disk, with ``mode``. A failure removes it."""
    partial = partial_name(name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(partial, flags, 0o600, dir_fd=directory)
    try:
        with open(fd, "wb") as file:
            os.fchmod(file.fileno(), mode)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        os.unlink(partial, dir_fd=directory)
        raise
    return partial
