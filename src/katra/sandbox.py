"""The seccomp launcher of a parser of untrusted input (ADR 0165).

:func:`katra.diagrams.read_diagram` and :func:`katra.images.decode_image` run
``python -I -S sandbox.py <parser> <command>``, where ``<parser>`` is a key of
:data:`CONFINEMENTS`. The launcher sets the memory limit of the parser, sets
``no_new_privs``, puts on the seccomp filter of the parser, and then replaces
itself with the command through ``execve``. So the command and each thread of
it run under the filter, and no process of the command runs without it.

The filter refuses each system call of its table with the errno of the table.
It also refuses a ``clone`` that makes a process and not a thread, a
``clone`` with a namespace flag, a signal to each process but the command
itself, and each ``fcntl`` or ``ioctl`` command that makes the kernel send the
signals of a file to a process. :data:`READER_DENIED` is the table of the
diagram reader, and :data:`DECODER_DENIED` the table of the image decoder.

The filter holds the system call numbers of x86_64. On another architecture,
or where the kernel refuses the filter, the launcher writes the reason to
stderr and exits with :data:`FAULT_EXIT`, and runs no command. So does a
parser that :data:`CONFINEMENTS` does not name.

The launcher imports only the standard library, because ``-I -S`` gives it no
package and no ``PYTHON*`` variable.
"""

from __future__ import annotations

import ctypes
import errno
import os
import resource
import struct
import sys
from collections.abc import Mapping
from typing import Literal, NamedTuple

#: The exit code of the launcher where it knows no such parser, or where it
#: cannot set the memory limit or put on the filter. Node, the reader's
#: bundle and the image decoder give no such code.
FAULT_EXIT = 125

#: Each system call that a filter reads, by its Linux name.
SystemCall = Literal[
    "open",
    "openat",
    "openat2",
    "creat",
    "open_by_handle_at",
    "truncate",
    "rename",
    "mkdir",
    "rmdir",
    "link",
    "unlink",
    "symlink",
    "chmod",
    "chown",
    "lchown",
    "utime",
    "mknod",
    "setxattr",
    "lsetxattr",
    "removexattr",
    "lremovexattr",
    "utimes",
    "mkdirat",
    "mknodat",
    "fchownat",
    "futimesat",
    "unlinkat",
    "renameat",
    "linkat",
    "symlinkat",
    "fchmodat",
    "utimensat",
    "renameat2",
    "fchmodat2",
    "socket",
    "socketpair",
    "clone",
    "fork",
    "vfork",
    "kill",
    "fcntl",
    "ioctl",
    "ptrace",
    "rt_sigqueueinfo",
    "pivot_root",
    "mount",
    "umount2",
    "tkill",
    "tgkill",
    "unshare",
    "rt_tgsigqueueinfo",
    "setns",
    "process_vm_readv",
    "process_vm_writev",
    "execveat",
    "pidfd_send_signal",
    "io_uring_setup",
    "io_uring_enter",
    "io_uring_register",
    "open_tree",
    "move_mount",
    "fsopen",
    "fsconfig",
    "fsmount",
    "fspick",
    "pidfd_open",
    "clone3",
    "mount_setattr",
]

#: The x86_64 number of each system call that the filter reads.
_X86_64: dict[SystemCall, int] = {
    "open": 2,
    "openat": 257,
    "openat2": 437,
    "creat": 85,
    "open_by_handle_at": 304,
    "truncate": 76,
    "rename": 82,
    "mkdir": 83,
    "rmdir": 84,
    "link": 86,
    "unlink": 87,
    "symlink": 88,
    "chmod": 90,
    "chown": 92,
    "lchown": 94,
    "utime": 132,
    "mknod": 133,
    "setxattr": 188,
    "lsetxattr": 189,
    "removexattr": 197,
    "lremovexattr": 198,
    "utimes": 235,
    "mkdirat": 258,
    "mknodat": 259,
    "fchownat": 260,
    "futimesat": 261,
    "unlinkat": 263,
    "renameat": 264,
    "linkat": 265,
    "symlinkat": 266,
    "fchmodat": 268,
    "utimensat": 280,
    "renameat2": 316,
    "fchmodat2": 452,
    "socket": 41,
    "socketpair": 53,
    "clone": 56,
    "fork": 57,
    "vfork": 58,
    "kill": 62,
    "fcntl": 72,
    "ioctl": 16,
    "ptrace": 101,
    "rt_sigqueueinfo": 129,
    "pivot_root": 155,
    "mount": 165,
    "umount2": 166,
    "tkill": 200,
    "tgkill": 234,
    "unshare": 272,
    "rt_tgsigqueueinfo": 297,
    "setns": 308,
    "process_vm_readv": 310,
    "process_vm_writev": 311,
    "execveat": 322,
    "pidfd_send_signal": 424,
    "io_uring_setup": 425,
    "io_uring_enter": 426,
    "io_uring_register": 427,
    "open_tree": 428,
    "move_mount": 429,
    "fsopen": 430,
    "fsconfig": 431,
    "fsmount": 432,
    "fspick": 433,
    "pidfd_open": 434,
    "clone3": 435,
    "mount_setattr": 442,
}

#: Each system call that the diagram reader never makes, and the errno it
#: gets: each network socket, each new process, ``io_uring``, ``ptrace``, the
#: memory of another process, and each namespace and mount call. ``clone3``
#: and ``io_uring_setup`` get ``ENOSYS``, so that the C library and libuv use
#: ``clone`` and plain reads in their place.
READER_DENIED: Mapping[SystemCall, int] = {
    "socket": errno.EACCES,
    "socketpair": errno.EACCES,
    "fork": errno.EPERM,
    "vfork": errno.EPERM,
    "clone3": errno.ENOSYS,
    "execveat": errno.EPERM,
    "pidfd_open": errno.EPERM,
    "pidfd_send_signal": errno.EPERM,
    "io_uring_setup": errno.ENOSYS,
    "io_uring_enter": errno.ENOSYS,
    "io_uring_register": errno.ENOSYS,
    "ptrace": errno.EPERM,
    "process_vm_readv": errno.EPERM,
    "process_vm_writev": errno.EPERM,
    "unshare": errno.EPERM,
    "setns": errno.EPERM,
    "mount": errno.EPERM,
    "umount2": errno.EPERM,
    "pivot_root": errno.EPERM,
    "open_tree": errno.EPERM,
    "move_mount": errno.EPERM,
    "fsopen": errno.EPERM,
    "fsconfig": errno.EPERM,
    "fsmount": errno.EPERM,
    "fspick": errno.EPERM,
    "mount_setattr": errno.EPERM,
}

#: Each system call that the image decoder never makes: each call of
#: :data:`READER_DENIED`, each call that opens a file by a path or by a
#: handle, and each call that changes a file, a directory or a link by its
#: path. The decoder reads the image on stdin and writes the PNG on stdout,
#: and it is a static binary, so it opens no file, also at its start.
DECODER_DENIED: Mapping[SystemCall, int] = {
    **READER_DENIED,
    "open": errno.EACCES,
    "openat": errno.EACCES,
    "openat2": errno.EACCES,
    "creat": errno.EACCES,
    "open_by_handle_at": errno.EACCES,
    "truncate": errno.EACCES,
    "rename": errno.EACCES,
    "mkdir": errno.EACCES,
    "rmdir": errno.EACCES,
    "link": errno.EACCES,
    "unlink": errno.EACCES,
    "symlink": errno.EACCES,
    "chmod": errno.EACCES,
    "chown": errno.EACCES,
    "lchown": errno.EACCES,
    "utime": errno.EACCES,
    "mknod": errno.EACCES,
    "setxattr": errno.EACCES,
    "lsetxattr": errno.EACCES,
    "removexattr": errno.EACCES,
    "lremovexattr": errno.EACCES,
    "utimes": errno.EACCES,
    "mkdirat": errno.EACCES,
    "mknodat": errno.EACCES,
    "fchownat": errno.EACCES,
    "futimesat": errno.EACCES,
    "unlinkat": errno.EACCES,
    "renameat": errno.EACCES,
    "linkat": errno.EACCES,
    "symlinkat": errno.EACCES,
    "fchmodat": errno.EACCES,
    "utimensat": errno.EACCES,
    "renameat2": errno.EACCES,
    "fchmodat2": errno.EACCES,
}

#: Each parser that the launcher runs.
Parser = Literal["diagram-reader", "image-decoder"]


class Confinement(NamedTuple):
    """The limits of one parser: the system calls that its filter refuses,
    the limit of its address space in bytes or ``None``, and the highest
    system call number that its filter lets through or ``None``.

    Node reserves more address space than it uses, so the diagram reader gets
    its memory limit from a Node option instead. The C library and libuv of
    Node can try a call that a newer kernel adds, so the reader's filter
    reads no highest number. The static decoder makes no call newer than
    ``fchmodat2``, so its filter refuses each call newer than ``fchmodat2``
    with ``ENOSYS``."""

    denied: Mapping[SystemCall, int]
    address_space: int | None
    newest_call: int | None


#: The limits of each parser, by its name on the command line.
CONFINEMENTS: Mapping[Parser, Confinement] = {
    "diagram-reader": Confinement(READER_DENIED, None, None),
    "image-decoder": Confinement(DECODER_DENIED, 512 * 1024**2, _X86_64["fchmodat2"]),
}

#: The system calls that send a signal to the process or thread group of
#: their first argument. The filter lets each one through only for the
#: command itself.
_SIGNALS: tuple[SystemCall, ...] = (
    "kill",
    "tkill",
    "tgkill",
    "rt_sigqueueinfo",
    "rt_tgsigqueueinfo",
)

#: The commands that set which process gets the signals of a file, or which
#: signal an ``O_ASYNC`` file sends, by the call that takes them: ``fcntl``
#: ``F_SETOWN``, ``F_SETSIG`` and ``F_SETOWN_EX``, and ``ioctl`` ``FIOSETOWN``
#: and ``SIOCSPGRP``. The kernel then sends a signal to that process, so the
#: filter refuses each command.
_SIGNAL_OWNER_COMMANDS: dict[SystemCall, tuple[int, ...]] = {
    "fcntl": (8, 10, 15),
    "ioctl": (0x8901, 0x8902),
}

#: The ``clone`` flag of a thread, and each namespace flag of ``clone``.
_CLONE_THREAD = 0x00010000
_CLONE_NAMESPACES = 0x7E020000

# Classic BPF: the instructions, the fields of ``struct seccomp_data``, and
# the actions of a seccomp filter.
_LOAD_WORD = 0x20
_JUMP_EQUAL = 0x15
_JUMP_AT_LEAST = 0x35
_JUMP_ANY_BIT = 0x45
_RETURN = 0x06
_NR, _ARCH, _ARG0, _ARG1 = 0, 4, 16, 24
_AUDIT_ARCH_X86_64 = 0xC000003E
_X32_SYSCALL_BIT = 0x40000000
_ALLOW = 0x7FFF0000
_ERRNO = 0x00050000
_KILL_PROCESS = 0x80000000

_PR_SET_DUMPABLE = 4
_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2


def command(parser: Parser, *argv: str) -> list[str]:
    """The command that runs ``argv`` under the limits of ``parser``."""
    return [sys.executable, "-I", "-S", __file__, parser, *argv]


class SandboxFault(OSError):
    """The kernel refused ``no_new_privs`` or the filter, or the host is not
    x86_64 Linux."""


def _op(code: int, k: int, jump_true: int = 0, jump_false: int = 0) -> bytes:
    """One ``struct sock_filter``."""
    return struct.pack("HBBI", code, jump_true, jump_false, k)


def filter_program(
    denied: Mapping[SystemCall, int], own_pid: int, newest_call: int | None
) -> list[bytes]:
    """The instructions of the filter that refuses ``denied``, each signal
    to a process but ``own_pid``, and each call above ``newest_call``."""
    ops = [
        _op(_LOAD_WORD, _ARCH),
        _op(_JUMP_EQUAL, _AUDIT_ARCH_X86_64, 1, 0),
        _op(_RETURN, _KILL_PROCESS),
        _op(_LOAD_WORD, _NR),
        _op(_JUMP_AT_LEAST, _X32_SYSCALL_BIT, 0, 1),
        _op(_RETURN, _ERRNO | errno.ENOSYS),
    ]
    if newest_call is not None:
        ops += [
            _op(_JUMP_AT_LEAST, newest_call + 1, 0, 1),
            _op(_RETURN, _ERRNO | errno.ENOSYS),
        ]
    for name, code in denied.items():
        ops += [_op(_JUMP_EQUAL, _X86_64[name], 0, 1), _op(_RETURN, _ERRNO | code)]
    ops += [
        _op(_JUMP_EQUAL, _X86_64["clone"], 0, 5),
        _op(_LOAD_WORD, _ARG0),
        _op(_JUMP_ANY_BIT, _CLONE_NAMESPACES, 2, 0),
        _op(_JUMP_ANY_BIT, _CLONE_THREAD, 0, 1),
        _op(_RETURN, _ALLOW),
        _op(_RETURN, _ERRNO | errno.EPERM),
    ]
    for name, commands in _SIGNAL_OWNER_COMMANDS.items():
        count = len(commands)
        ops += [
            _op(_JUMP_EQUAL, _X86_64[name], 0, count + 3),
            _op(_LOAD_WORD, _ARG1),
        ]
        ops += [
            _op(_JUMP_EQUAL, command, count - index, 0)
            for index, command in enumerate(commands)
        ]
        ops += [_op(_RETURN, _ALLOW), _op(_RETURN, _ERRNO | errno.EPERM)]
    count = len(_SIGNALS)
    ops += [
        _op(_JUMP_EQUAL, _X86_64[name], count - index, 0)
        for index, name in enumerate(_SIGNALS)
    ]
    ops += [
        _op(_RETURN, _ALLOW),
        _op(_LOAD_WORD, _ARG0),
        _op(_JUMP_EQUAL, own_pid, 0, 1),
        _op(_RETURN, _ALLOW),
        _op(_RETURN, _ERRNO | errno.EPERM),
    ]
    return ops


def _prctl(*args: int | ctypes.c_void_p) -> None:
    """Call ``prctl`` and raise :class:`SandboxFault` where it fails."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(*args, *(0,) * (5 - len(args))) != 0:
        code = ctypes.get_errno()
        raise SandboxFault(code, f"prctl {args[0]}: {os.strerror(code)}")


def set_not_dumpable() -> None:
    """Make this process not dumpable, so that no other process of its user
    reads its ``/proc`` environment or memory, or attaches a debugger."""
    if sys.platform == "linux":
        _prctl(_PR_SET_DUMPABLE, 0)


def put_on_filter(confinement: Confinement) -> None:
    """Set ``no_new_privs`` and put on the filter of ``confinement``."""
    machine = os.uname().machine
    if sys.platform != "linux" or machine != "x86_64":
        raise SandboxFault(
            errno.ENOSYS, f"the filter holds x86_64 numbers; this host is {machine}"
        )
    ops = filter_program(confinement.denied, os.getpid(), confinement.newest_call)
    code = ctypes.create_string_buffer(b"".join(ops))

    class _Program(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    program = _Program(len(ops), ctypes.addressof(code))
    _prctl(_PR_SET_NO_NEW_PRIVS, 1)
    _prctl(
        _PR_SET_SECCOMP,
        _SECCOMP_MODE_FILTER,
        ctypes.c_void_p(ctypes.addressof(program)),
    )


def main(argv: list[str]) -> None:
    """Put on the limits of the parser ``argv[0]``, then run the command
    ``argv[1:]`` in this process.

    The command gets the environment of the caller. Python's start adds
    ``LC_CTYPE`` under the C locale, so the launcher removes it.
    """
    parser, *command = argv
    env = {name: value for name, value in os.environ.items() if name != "LC_CTYPE"}
    try:
        confinement = CONFINEMENTS[parser]  # type: ignore[index]
    except KeyError:
        print(f"the launcher knows no parser {parser!r}", file=sys.stderr)
        raise SystemExit(FAULT_EXIT) from None
    try:
        if confinement.address_space is not None:
            limit = confinement.address_space
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        put_on_filter(confinement)
        os.execve(command[0], command, env)
    except (OSError, ValueError) as fault:
        print(f"the sandbox of the {parser} cannot start: {fault}", file=sys.stderr)
        raise SystemExit(FAULT_EXIT) from None


if __name__ == "__main__":
    main(sys.argv[1:])
