"""The seccomp launcher of a parser of untrusted input (ADR 0165).

:func:`katra.diagrams.read_diagram` and :func:`katra.images.decode_image` run
``python -I -S sandbox.py <parser> <command>``, where ``<parser>`` is a key of
:data:`CONFINEMENTS`. The launcher sets the memory limit of the parser, sets
``no_new_privs``, puts on the seccomp filter of the parser, and then replaces
itself with the command through ``execve``. So the command and each thread of
it run under the filter, and no process of the command runs without it.

The row of the parser in :data:`CONFINEMENTS` gives the mode of its filter.
A ``deny`` filter refuses each system call of its table with the errno of the
table. It also refuses a ``clone`` that makes a process and not a thread, a
``clone`` with a namespace flag, each call of :data:`PROCESS_TARGETS` that
names another process, a process group or a user, each ``fcntl``,
``ioctl`` or ``prctl`` command of :data:`_REFUSED_COMMANDS`, and each
``open`` or ``openat`` of :data:`_OPEN_FLAGS` with a flag that writes.
:data:`READER_DENIED` is the table of the diagram reader.
It refuses each other call that makes, changes or deletes a file or a
folder, so the reader opens a file only to read it and writes no file.

An ``allow`` filter lets through only the calls of its table, and refuses
each other call with ``EPERM``. :data:`DECODER_ALLOWED` is the table of the
image decoder. The table holds no ``execve``, so the launcher opens the
command as a file descriptor before the filter, and the filter lets through
each ``execveat`` whose directory descriptor is that descriptor. A filter
reads no path, and the kernel ignores the directory descriptor of an
absolute path, so that rule also lets through an ``execveat`` of an absolute
path. So the command puts on a second filter that refuses each ``execveat``
as its first step, before it reads its input, and it cannot run another
program. The filter lets through the ``seccomp`` call that puts on one more
filter, with no flag, for that step.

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
from typing import Literal, NamedTuple, assert_never

#: The exit code of the launcher where it knows no such parser, or where it
#: cannot set the memory limit or put on the filter. Node, the reader's
#: bundle and the image decoder give no such code.
FAULT_EXIT = 125

#: Each system call that a filter reads, by its Linux name.
SystemCall = Literal[
    "read",
    "write",
    "poll",
    "mmap",
    "mprotect",
    "munmap",
    "brk",
    "rt_sigaction",
    "rt_sigprocmask",
    "mremap",
    "madvise",
    "exit",
    "sigaltstack",
    "arch_prctl",
    "set_tid_address",
    "exit_group",
    "seccomp",
    "getrandom",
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
    "setpriority",
    "sched_setparam",
    "sched_setscheduler",
    "sched_setaffinity",
    "quotactl",
    "keyctl",
    "ioprio_set",
    "migrate_pages",
    "get_robust_list",
    "move_pages",
    "perf_event_open",
    "prlimit64",
    "kcmp",
    "sched_setattr",
    "bpf",
    "pidfd_getfd",
    "process_madvise",
    "quotactl_fd",
    "process_mrelease",
    "prctl",
    "open",
    "openat",
    "openat2",
    "creat",
    "mkdir",
    "mkdirat",
    "mknod",
    "mknodat",
    "rename",
    "renameat",
    "renameat2",
    "link",
    "linkat",
    "symlink",
    "symlinkat",
    "unlink",
    "unlinkat",
    "rmdir",
    "truncate",
    "ftruncate",
    "chmod",
    "fchmod",
    "fchmodat",
    "chown",
    "fchown",
    "lchown",
    "fchownat",
    "utime",
    "utimes",
    "futimesat",
    "utimensat",
    "setxattr",
    "lsetxattr",
    "fsetxattr",
    "setxattrat",
    "removexattr",
    "lremovexattr",
    "fremovexattr",
    "removexattrat",
    "open_by_handle_at",
]

#: The x86_64 number of each system call that the filter reads.
_X86_64: dict[SystemCall, int] = {
    "read": 0,
    "write": 1,
    "poll": 7,
    "mmap": 9,
    "mprotect": 10,
    "munmap": 11,
    "brk": 12,
    "rt_sigaction": 13,
    "rt_sigprocmask": 14,
    "mremap": 25,
    "madvise": 28,
    "exit": 60,
    "sigaltstack": 131,
    "arch_prctl": 158,
    "set_tid_address": 218,
    "exit_group": 231,
    "seccomp": 317,
    "getrandom": 318,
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
    "setpriority": 141,
    "sched_setparam": 142,
    "sched_setscheduler": 144,
    "sched_setaffinity": 203,
    "quotactl": 179,
    "keyctl": 250,
    "ioprio_set": 251,
    "migrate_pages": 256,
    "get_robust_list": 274,
    "move_pages": 279,
    "perf_event_open": 298,
    "prlimit64": 302,
    "kcmp": 312,
    "sched_setattr": 314,
    "bpf": 321,
    "pidfd_getfd": 438,
    "process_madvise": 440,
    "quotactl_fd": 443,
    "process_mrelease": 448,
    "prctl": 157,
    "open": 2,
    "openat": 257,
    "openat2": 437,
    "creat": 85,
    "mkdir": 83,
    "mkdirat": 258,
    "mknod": 133,
    "mknodat": 259,
    "rename": 82,
    "renameat": 264,
    "renameat2": 316,
    "link": 86,
    "linkat": 265,
    "symlink": 88,
    "symlinkat": 266,
    "unlink": 87,
    "unlinkat": 263,
    "rmdir": 84,
    "truncate": 76,
    "ftruncate": 77,
    "chmod": 90,
    "fchmod": 91,
    "fchmodat": 268,
    "chown": 92,
    "fchown": 93,
    "lchown": 94,
    "fchownat": 260,
    "utime": 132,
    "utimes": 235,
    "futimesat": 261,
    "utimensat": 280,
    "setxattr": 188,
    "lsetxattr": 189,
    "fsetxattr": 190,
    "setxattrat": 463,
    "removexattr": 197,
    "lremovexattr": 198,
    "fremovexattr": 199,
    "removexattrat": 466,
    "open_by_handle_at": 304,
}

#: Each system call that the diagram reader never makes, and the errno it
#: gets: each network socket, each new process, ``io_uring``, ``ptrace``, the
#: memory of another process, each namespace and mount call, each call that
#: can name another process, a process group or a user where the filter
#: cannot read the name, or where the reader has no use for the call, and
#: each call that makes, changes or deletes a file or a folder. ``clone3``,
#: ``io_uring_setup`` and ``openat2`` get ``ENOSYS``, so that the C library
#: and libuv use ``clone``, plain reads and ``openat`` in their place. The
#: filter cannot read the flags of ``openat2``, which are in a struct, and it
#: reads the flags of ``open`` and ``openat`` through :data:`_OPEN_FLAGS`.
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
    "pidfd_getfd": errno.EPERM,
    "process_madvise": errno.EPERM,
    "process_mrelease": errno.EPERM,
    "kcmp": errno.EPERM,
    "get_robust_list": errno.EPERM,
    "perf_event_open": errno.EPERM,
    "bpf": errno.EPERM,
    "keyctl": errno.EPERM,
    "quotactl": errno.EPERM,
    "quotactl_fd": errno.EPERM,
    "openat2": errno.ENOSYS,
    "fchmodat2": errno.EPERM,
    "creat": errno.EPERM,
    "mkdir": errno.EPERM,
    "mkdirat": errno.EPERM,
    "mknod": errno.EPERM,
    "mknodat": errno.EPERM,
    "rename": errno.EPERM,
    "renameat": errno.EPERM,
    "renameat2": errno.EPERM,
    "link": errno.EPERM,
    "linkat": errno.EPERM,
    "symlink": errno.EPERM,
    "symlinkat": errno.EPERM,
    "unlink": errno.EPERM,
    "unlinkat": errno.EPERM,
    "rmdir": errno.EPERM,
    "truncate": errno.EPERM,
    "ftruncate": errno.EPERM,
    "chmod": errno.EPERM,
    "fchmod": errno.EPERM,
    "fchmodat": errno.EPERM,
    "chown": errno.EPERM,
    "fchown": errno.EPERM,
    "lchown": errno.EPERM,
    "fchownat": errno.EPERM,
    "utime": errno.EPERM,
    "utimes": errno.EPERM,
    "futimesat": errno.EPERM,
    "utimensat": errno.EPERM,
    "setxattr": errno.EPERM,
    "lsetxattr": errno.EPERM,
    "fsetxattr": errno.EPERM,
    "setxattrat": errno.EPERM,
    "removexattr": errno.EPERM,
    "lremovexattr": errno.EPERM,
    "fremovexattr": errno.EPERM,
    "removexattrat": errno.EPERM,
    "open_by_handle_at": errno.EPERM,
}

#: Each system call that the image decoder makes, from a trace of the
#: decoder on each of its six formats and on the shrink: the start of musl
#: and of the Rust runtime, the reads of stdin, the writes of stdout and
#: stderr, the memory calls, and the exit. The decoder opens no file, starts
#: no thread and no process, and sends no signal, so its filter allows no
#: such call. The filter also allows each ``execveat`` of the launcher's
#: descriptor of the decoder, and a ``seccomp`` call that adds a filter with
#: no flag, which the decoder makes to refuse each ``execveat`` itself.
DECODER_ALLOWED: frozenset[SystemCall] = frozenset(
    {
        "read",
        "write",
        "poll",
        "mmap",
        "mprotect",
        "munmap",
        "brk",
        "rt_sigaction",
        "rt_sigprocmask",
        "mremap",
        "madvise",
        "exit",
        "sigaltstack",
        "arch_prctl",
        "set_tid_address",
        "exit_group",
        "getrandom",
    }
)

#: How a filter reads its table: ``allow`` lets through only the calls of
#: the table, and ``deny`` refuses only the calls of the table.
FilterMode = Literal["allow", "deny"]

#: Each parser that the launcher runs.
Parser = Literal["diagram-reader", "image-decoder"]


class Confinement(NamedTuple):
    """The limits of one parser.

    ``mode`` says how the filter reads ``calls``. An ``allow`` row holds the
    set of calls that the filter lets through. A ``deny`` row holds the calls
    that the filter refuses, each with its errno. In ``allow`` mode the
    filter refuses each other call with ``EPERM``, not with a kill. A refused
    call gives the parser only an error. A rare path of the C library that
    meets an error then fails the decode, and the process does not stop with
    no output.

    ``address_space`` is the limit of the address space in bytes, or
    ``None``. Node reserves more address space than it uses, so the diagram
    reader gets its memory limit from a Node option instead.

    ``newest_call`` is ``None``, or a system call number: the filter refuses
    each higher number with ``ENOSYS``. The C library and libuv of Node can
    try a call that a newer kernel adds, so the reader's row holds ``None``.
    """

    mode: FilterMode
    calls: Mapping[SystemCall, int] | frozenset[SystemCall]
    address_space: int | None
    newest_call: int | None


#: The limits of each parser, by its name on the command line.
CONFINEMENTS: Mapping[Parser, Confinement] = {
    "diagram-reader": Confinement("deny", READER_DENIED, None, None),
    "image-decoder": Confinement(
        "allow", DECODER_ALLOWED, 512 * 1024**2, _X86_64["fchmodat2"]
    ),
}


class Target(NamedTuple):
    """Where a system call names the process that it acts on.

    ``pid`` is the index of the argument that holds the process ID. ``zero``
    says whether the ID 0 names the caller. ``which`` is ``None`` where the
    ID always names a process. Otherwise it is the index of the argument that
    says whether the ID names a process, a process group or a user, and
    ``process`` is its value for a process.
    """

    pid: int
    zero: bool
    which: int | None = None
    process: int = 0


#: Each system call that can act on another process, on a process group or on
#: each process of a user, and that a ``deny`` filter lets through only where
#: it names the parser itself: by its process ID, or by 0 where 0 names the
#: caller. Each other call that can act on another process is in
#: :data:`READER_DENIED`, or its commands that act on another process are in
#: :data:`_REFUSED_COMMANDS`. A call that only reads a fact of another process,
#: such as ``getpriority``, goes through. The filter reads no thread ID, so a
#: thread of the parser that names itself by its own thread ID gets ``EPERM``.
#: ``kill`` with 0 names the process group of the caller, which holds the
#: service, so the signals take no 0. ``setpriority`` and ``ioprio_set`` name a
#: process only with ``PRIO_PROCESS`` and ``IOPRIO_WHO_PROCESS``.
PROCESS_TARGETS: Mapping[SystemCall, Target] = {
    "kill": Target(0, zero=False),
    "tkill": Target(0, zero=False),
    "tgkill": Target(0, zero=False),
    "rt_sigqueueinfo": Target(0, zero=False),
    "rt_tgsigqueueinfo": Target(0, zero=False),
    "prlimit64": Target(0, zero=True),
    "setpriority": Target(1, zero=True, which=0, process=0),
    "ioprio_set": Target(1, zero=True, which=0, process=1),
    "sched_setparam": Target(0, zero=True),
    "sched_setscheduler": Target(0, zero=True),
    "sched_setaffinity": Target(0, zero=True),
    "sched_setattr": Target(0, zero=True),
    "migrate_pages": Target(0, zero=True),
    "move_pages": Target(0, zero=True),
}


class Commands(NamedTuple):
    """The commands of one system call that a ``deny`` filter refuses:
    ``argument`` is the index of the argument that holds the command."""

    argument: int
    refused: tuple[int, ...]


#: The commands that a ``deny`` filter refuses, by the call that takes them.
#: ``fcntl`` ``F_SETOWN``, ``F_SETSIG`` and ``F_SETOWN_EX``, and ``ioctl``
#: ``FIOSETOWN`` and ``SIOCSPGRP``, set which process gets the signals of a
#: file, or which signal an ``O_ASYNC`` file sends. ``ioctl`` ``TIOCSPGRP``
#: sets the process group that gets the signals of a terminal, and
#: ``TIOCSTI`` puts input in a terminal that another process reads.
#: ``prctl`` ``PR_SCHED_CORE`` reads or sets the core scheduling cookie of
#: another process, a thread group or a process group. ``ioctl``
#: ``FS_IOC_SETFLAGS``, ``FS_IOC_FSSETXATTR``, ``FS_IOC_SETVERSION``,
#: ``FS_IOC_ENABLE_VERITY`` and ``FS_IOC_SET_ENCRYPTION_POLICY`` change a
#: file or a folder through a descriptor that is open only to read. A
#: ``deny`` filter refuses each command, and lets through each other command
#: of the call.
_REFUSED_COMMANDS: dict[SystemCall, Commands] = {
    "fcntl": Commands(1, (8, 10, 15)),
    "ioctl": Commands(
        1,
        (
            0x8901,
            0x8902,
            0x5410,
            0x5412,
            0x40086602,
            0x401C5820,
            0x40087602,
            0x40806685,
            0x800C6613,
        ),
    ),
    "prctl": Commands(0, (62,)),
}

#: The index of the flags argument of each call that opens a file by its
#: path. A ``deny`` filter refuses each open with a flag of
#: :data:`_WRITE_FLAGS` with ``EPERM``, so the parser opens a file only to
#: read it. Node's permission model does not check some files that Node and
#: V8 write, such as a trace log or a heap snapshot. This rule refuses each
#: such write.
_OPEN_FLAGS: dict[SystemCall, int] = {"open": 1, "openat": 2}

#: ``O_WRONLY``, ``O_RDWR``, ``O_CREAT``, ``O_TRUNC`` and ``O_APPEND``. An
#: ``O_TMPFILE`` open also needs ``O_WRONLY`` or ``O_RDWR``.
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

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
_NR, _ARCH = 0, 4
_AUDIT_ARCH_X86_64 = 0xC000003E
_X32_SYSCALL_BIT = 0x40000000
_ALLOW = 0x7FFF0000
_ERRNO = 0x00050000
_KILL_PROCESS = 0x80000000

_PR_SET_DUMPABLE = 4
_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2
_SECCOMP_SET_MODE_FILTER = 1


def command(parser: Parser, *argv: str) -> list[str]:
    """The command that runs ``argv`` under the limits of ``parser``."""
    return [sys.executable, "-I", "-S", __file__, parser, *argv]


class SandboxFault(OSError):
    """The kernel refused ``no_new_privs`` or the filter, or the host is not
    x86_64 Linux."""


def _arg(index: int) -> int:
    """The offset in ``struct seccomp_data`` of the low word of the argument
    at ``index``: the arguments start at byte 16, eight bytes each."""
    return 16 + 8 * index


def _op(code: int, k: int, jump_true: int = 0, jump_false: int = 0) -> bytes:
    """One ``struct sock_filter``."""
    return struct.pack("HBBI", code, jump_true, jump_false, k)


def filter_program(
    confinement: Confinement, own_pid: int, exec_fd: int | None
) -> list[bytes]:
    """The instructions of the filter of ``confinement``.

    Each filter kills a call of another architecture, refuses each x32 call,
    and refuses each call above ``newest_call`` with ``ENOSYS``. Then a
    ``deny`` filter refuses its calls and each call that names a process but
    ``own_pid``, and an ``allow`` filter lets through its calls and the
    ``execveat`` of ``exec_fd``.
    """
    ops = [
        _op(_LOAD_WORD, _ARCH),
        _op(_JUMP_EQUAL, _AUDIT_ARCH_X86_64, 1, 0),
        _op(_RETURN, _KILL_PROCESS),
        _op(_LOAD_WORD, _NR),
        _op(_JUMP_AT_LEAST, _X32_SYSCALL_BIT, 0, 1),
        _op(_RETURN, _ERRNO | errno.ENOSYS),
    ]
    if confinement.newest_call is not None:
        ops += [
            _op(_JUMP_AT_LEAST, confinement.newest_call + 1, 0, 1),
            _op(_RETURN, _ERRNO | errno.ENOSYS),
        ]
    match confinement.mode:
        case "allow":
            if not isinstance(confinement.calls, frozenset) or exec_fd is None:
                raise SandboxFault(errno.EINVAL, "an allow filter needs its set")
            return ops + _allowed(confinement.calls, exec_fd)
        case "deny":
            if isinstance(confinement.calls, frozenset):
                raise SandboxFault(errno.EINVAL, "a deny filter needs its errnos")
            return ops + _denied(confinement.calls, own_pid)
        case _:
            assert_never(confinement.mode)


def _allowed(allowed: frozenset[SystemCall], exec_fd: int) -> list[bytes]:
    """Let through ``allowed``, the ``execveat`` of ``exec_fd`` and the
    ``seccomp`` call that adds a filter with no flag, and refuse each other
    call with ``EPERM``. A flag of ``seccomp`` can make a descriptor or
    change the filters of each thread, so the filter refuses each flag."""
    ops = []
    for name in sorted(allowed):
        ops += [_op(_JUMP_EQUAL, _X86_64[name], 0, 1), _op(_RETURN, _ALLOW)]
    return ops + [
        _op(_JUMP_EQUAL, _X86_64["seccomp"], 0, 6),
        _op(_LOAD_WORD, _arg(0)),
        _op(_JUMP_EQUAL, _SECCOMP_SET_MODE_FILTER, 0, 3),
        _op(_LOAD_WORD, _arg(1)),
        _op(_JUMP_EQUAL, 0, 0, 1),
        _op(_RETURN, _ALLOW),
        _op(_RETURN, _ERRNO | errno.EPERM),
        _op(_JUMP_EQUAL, _X86_64["execveat"], 0, 3),
        _op(_LOAD_WORD, _arg(0)),
        _op(_JUMP_EQUAL, exec_fd, 0, 1),
        _op(_RETURN, _ALLOW),
        _op(_RETURN, _ERRNO | errno.EPERM),
    ]


def _denied(denied: Mapping[SystemCall, int], own_pid: int) -> list[bytes]:
    """Refuse ``denied``, each open of :data:`_OPEN_FLAGS` for a write, and
    each call of :data:`PROCESS_TARGETS` that names a process but
    ``own_pid``, and let through each other call."""
    ops = []
    for name, code in denied.items():
        ops += [_op(_JUMP_EQUAL, _X86_64[name], 0, 1), _op(_RETURN, _ERRNO | code)]
    ops += [
        _op(_JUMP_EQUAL, _X86_64["clone"], 0, 5),
        _op(_LOAD_WORD, _arg(0)),
        _op(_JUMP_ANY_BIT, _CLONE_NAMESPACES, 2, 0),
        _op(_JUMP_ANY_BIT, _CLONE_THREAD, 0, 1),
        _op(_RETURN, _ALLOW),
        _op(_RETURN, _ERRNO | errno.EPERM),
    ]
    for name, commands in _REFUSED_COMMANDS.items():
        count = len(commands.refused)
        ops += [
            _op(_JUMP_EQUAL, _X86_64[name], 0, count + 3),
            _op(_LOAD_WORD, _arg(commands.argument)),
        ]
        ops += [
            _op(_JUMP_EQUAL, command, count - index, 0)
            for index, command in enumerate(commands.refused)
        ]
        ops += [_op(_RETURN, _ALLOW), _op(_RETURN, _ERRNO | errno.EPERM)]
    for name, argument in _OPEN_FLAGS.items():
        ops += [
            _op(_JUMP_EQUAL, _X86_64[name], 0, 4),
            _op(_LOAD_WORD, _arg(argument)),
            _op(_JUMP_ANY_BIT, _WRITE_FLAGS, 0, 1),
            _op(_RETURN, _ERRNO | errno.EPERM),
            _op(_RETURN, _ALLOW),
        ]
    for name, target in PROCESS_TARGETS.items():
        block = _target_block(target, own_pid)
        ops += [_op(_JUMP_EQUAL, _X86_64[name], 0, len(block)), *block]
    return ops + [_op(_RETURN, _ALLOW)]


def _target_block(target: Target, own_pid: int) -> list[bytes]:
    """Refuse the call of ``target`` with ``EPERM``, unless it names a
    process and that process is ``own_pid``, or the caller by 0."""
    own = (own_pid, 0) if target.zero else (own_pid,)
    names = [_op(_LOAD_WORD, _arg(target.pid))]
    names += [
        _op(_JUMP_EQUAL, value, len(own) - index, 0) for index, value in enumerate(own)
    ]
    kind = []
    if target.which is not None:
        kind = [
            _op(_LOAD_WORD, _arg(target.which)),
            _op(_JUMP_EQUAL, target.process, 0, len(names)),
        ]
    return [*kind, *names, _op(_RETURN, _ERRNO | errno.EPERM), _op(_RETURN, _ALLOW)]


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


def put_on_filter(confinement: Confinement, exec_fd: int | None) -> None:
    """Set ``no_new_privs`` and put on the filter of ``confinement``."""
    machine = os.uname().machine
    if sys.platform != "linux" or machine != "x86_64":
        raise SandboxFault(
            errno.ENOSYS, f"the filter holds x86_64 numbers; this host is {machine}"
        )
    ops = filter_program(confinement, os.getpid(), exec_fd)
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
        match confinement.mode:
            case "allow":
                exec_fd = os.open(command[0], os.O_PATH | os.O_CLOEXEC)
                put_on_filter(confinement, exec_fd)
                os.execve(exec_fd, command, env)
            case "deny":
                put_on_filter(confinement, None)
                os.execve(command[0], command, env)
            case _:
                assert_never(confinement.mode)
    except (OSError, ValueError) as fault:
        print(f"the sandbox of the {parser} cannot start: {fault}", file=sys.stderr)
        raise SystemExit(FAULT_EXIT) from None


if __name__ == "__main__":
    main(sys.argv[1:])
