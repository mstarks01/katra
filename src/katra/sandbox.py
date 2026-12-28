"""The seccomp launcher of a parser of untrusted input (ADR 0165).

:func:`katra.diagrams.read_diagram` and :func:`katra.images.decode_image` run
``python -I -S sandbox.py <parser> <command>``, where ``<parser>`` is a key of
:data:`CONFINEMENTS`. The launcher sets the memory limit of the parser, sets
``no_new_privs``, puts on the seccomp filter of the parser, and then replaces
itself with the command through ``execve``. So the command and each thread of
it run under the filter, and no process of the command runs without it.

Each filter refuses each system call above :data:`NEWEST_CALL` with ``ENOSYS``.
The row of the parser in :data:`CONFINEMENTS` gives the mode of its filter. A
``deny`` filter refuses each system call of its table with the errno of the
table. It also refuses a ``clone`` that makes a process and not a thread, a
``clone`` with a namespace flag, each call of :data:`PROCESS_TARGETS` that
names another process, a process group or a user, each ``fcntl``, ``ioctl`` or
``prctl`` command of :data:`_REFUSED_COMMANDS`, and each ``open`` or ``openat``
of :data:`_OPEN_FLAGS` with a flag that writes. :data:`READER_DENIED` is the
table of the diagram reader. It refuses each other call that makes, changes or
deletes a file or a folder, so the reader opens a file only to read it and
writes no file.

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

**Landlock** (ADR 0165). Where the row of the parser sets ``landlock``, the
launcher asks the kernel for its Landlock ABI (:func:`landlock`) before the
filter. Where the kernel gives an ABI, the launcher puts on a rule set that
lets the command read only each ``--read`` folder of the launcher command, its
own binary and the system files of :data:`SYSTEM_READS`, and refuses each
other file access, each TCP connect and bind from ABI 4, and each signal and
each abstract UNIX socket connect out of the sandbox from ABI 6. Where the
kernel has no Landlock, the command runs under the other limits, and
:func:`katra.diagrams.reader_limits` names them. Where the kernel gives an ABI
but the rule set does not go on, or where the kernel gives an answer that
:data:`_LANDLOCK_STATES` does not name, the launcher exits with
:data:`FAULT_EXIT`.

The launcher imports only the standard library, because ``-I -S`` gives it no
package and no ``PYTHON*`` variable.
"""

from __future__ import annotations

import ctypes
import errno
import itertools
import os
import resource
import struct
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, NamedTuple, assert_never, get_args

#: The exit code of the launcher where it knows no such parser, or where it
#: cannot set the memory limit or put on the filter. Node, the reader's
#: bundle and the image decoder give no such code.
FAULT_EXIT = 125

#: Each system call that an ``allow`` filter lets through: the calls that the
#: image decoder makes (:data:`DECODER_ALLOWED`).
AllowedCall = Literal[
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
]

#: Each system call that a ``deny`` filter refuses with an errno: the calls
#: that the diagram reader never makes (:data:`READER_DENIED`).
DeniedCall = Literal[
    "socket",
    "socketpair",
    "fork",
    "vfork",
    "clone3",
    "execveat",
    "pidfd_open",
    "pidfd_send_signal",
    "io_uring_setup",
    "io_uring_enter",
    "io_uring_register",
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
    "unshare",
    "setns",
    "mount",
    "umount2",
    "pivot_root",
    "open_tree",
    "move_mount",
    "fsopen",
    "fsconfig",
    "fsmount",
    "fspick",
    "mount_setattr",
    "pidfd_getfd",
    "process_madvise",
    "process_mrelease",
    "kcmp",
    "get_robust_list",
    "perf_event_open",
    "bpf",
    "keyctl",
    "quotactl",
    "quotactl_fd",
    "openat2",
    "fchmodat2",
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
    "removexattr",
    "lremovexattr",
    "fremovexattr",
    "open_by_handle_at",
]

#: Each system call that names the process that it acts on by an argument
#: that the filter reads: :data:`PROCESS_TARGETS`.
TargetCall = Literal[
    "kill",
    "tkill",
    "tgkill",
    "rt_sigqueueinfo",
    "rt_tgsigqueueinfo",
    "prlimit64",
    "setpriority",
    "ioprio_set",
    "sched_setparam",
    "sched_setscheduler",
    "sched_setaffinity",
    "sched_setattr",
    "migrate_pages",
    "move_pages",
]

#: Each system call with commands that the filter refuses:
#: :data:`_REFUSED_COMMANDS`.
CommandCall = Literal["fcntl", "ioctl", "prctl"]

#: Each system call that opens a file by its path with its flags in an
#: argument that the filter reads: :data:`_OPEN_FLAGS`.
OpenCall = Literal["open", "openat"]

#: Each system call that a filter reads, by its Linux name. The diagram
#: reader's filter also reads each ``clone``, and the decoder's filter each
#: ``seccomp``.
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
    "removexattr",
    "lremovexattr",
    "fremovexattr",
    "open_by_handle_at",
]

#: The x86_64 number of each system call that the filter reads. Each number
#: is at or below :data:`NEWEST_CALL`.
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
    "removexattr": 197,
    "lremovexattr": 198,
    "fremovexattr": 199,
    "open_by_handle_at": 304,
}

#: The newest system call that each filter lets reach its table:
#: ``fchmodat2`` of Linux 6.6. Each filter refuses each higher number with
#: ``ENOSYS``, because a call that a later kernel adds can change a file or
#: act on another process, and no table names it. A parser then gets the
#: answer of a kernel that has no such call.
NEWEST_CALL = _X86_64["fchmodat2"]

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
READER_DENIED: Mapping[DeniedCall, int] = {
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
    "removexattr": errno.EPERM,
    "lremovexattr": errno.EPERM,
    "fremovexattr": errno.EPERM,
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
DECODER_ALLOWED: frozenset[AllowedCall] = frozenset(get_args(AllowedCall))

#: How a filter reads its table: ``allow`` lets through only the calls of
#: the table, and ``deny`` refuses only the calls of the table.
FilterMode = Literal["allow", "deny"]

#: Each parser that the launcher runs.
Parser = Literal["diagram-reader", "image-decoder"]


class Confinement(NamedTuple):
    """The limits of one parser.

    ``landlock`` says whether the launcher puts on a Landlock rule set where
    the kernel has Landlock (:func:`put_on_landlock`).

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
    """

    mode: FilterMode
    calls: Mapping[DeniedCall, int] | frozenset[AllowedCall]
    address_space: int | None
    landlock: bool


#: The limits of each parser, by its name on the command line. The image
#: decoder gets no Landlock rule set: its filter refuses each ``open`` and
#: ``openat``, so it opens no file.
CONFINEMENTS: Mapping[Parser, Confinement] = {
    "diagram-reader": Confinement("deny", READER_DENIED, None, landlock=True),
    "image-decoder": Confinement(
        "allow", DECODER_ALLOWED, 512 * 1024**2, landlock=False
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
PROCESS_TARGETS: Mapping[TargetCall, Target] = {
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
_REFUSED_COMMANDS: dict[CommandCall, Commands] = {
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
_OPEN_FLAGS: dict[OpenCall, int] = {"open": 1, "openat": 2}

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

#: What the kernel says of Landlock: ``on`` with an ABI version, ``off``
#: where the kernel holds Landlock but did not turn it on at boot
#: (``EOPNOTSUPP``), ``absent`` where the kernel has no such call or a
#: seccomp profile hides it (``ENOSYS``), ``refused`` where a seccomp profile
#: of the host or of its container refuses the call (``EPERM``, the errno of
#: Docker's default profile for a call that it does not list), and
#: ``unknown`` for each other answer.
#: :data:`NoLandlock` names the three states of a host with no Landlock.
NoLandlock = Literal["off", "absent", "refused"]
LandlockState = Literal["on", NoLandlock, "unknown"]


class Landlock(NamedTuple):
    """The answer of the kernel to the Landlock version query: its state,
    and the ABI version where the state is ``on``, else the errno."""

    state: LandlockState
    value: int


#: The state of each errno of the version query that the launcher knows. The
#: ``errno`` module, and no type of this service, states the numbers.
_LANDLOCK_STATES: Mapping[int, NoLandlock] = {
    errno.EOPNOTSUPP: "off",
    errno.ENOSYS: "absent",
    errno.EPERM: "refused",
}


class LandlockRights(NamedTuple):
    """The access rights that a rule set handles, so refuses where no rule
    lets them through: of files, of TCP, and of the scopes of the sandbox."""

    fs: int
    net: int
    scoped: int


#: The rights that a rule set handles, by the ABI that first knows them: each
#: file right (ABI 1), ``REFER`` (ABI 2), ``TRUNCATE`` (ABI 3), TCP bind and
#: connect (ABI 4), ``IOCTL_DEV`` (ABI 5), and the abstract UNIX socket and
#: signal scopes (ABI 6). A newer ABI gets the row of ABI 6.
LANDLOCK_RIGHTS: Mapping[int, LandlockRights] = {
    1: LandlockRights(0x1FFF, 0, 0),
    2: LandlockRights(0x3FFF, 0, 0),
    3: LandlockRights(0x7FFF, 0, 0),
    4: LandlockRights(0x7FFF, 0x3, 0),
    5: LandlockRights(0xFFFF, 0x3, 0),
    6: LandlockRights(0xFFFF, 0x3, 0x3),
}

_LANDLOCK_EXECUTE = 1 << 0
_LANDLOCK_READ_FILE = 1 << 2
_LANDLOCK_READ_DIR = 1 << 3

#: The system files that a parser under Landlock may read and run: the
#: dynamic loader, the shared libraries and the data under ``/usr``, the
#: cache of the loader, and the OpenSSL configuration under ``/etc/ssl``.
#: Node's OpenSSL opens ``/etc/ssl/openssl.cnf`` at its start, and stops
#: where the open gives ``EACCES``; it reads no file of ``/etc/ssl``
#: otherwise. No file of the service user is there, and ``/etc/ssl/private``
#: is not open to that user. A path that the host does not have gets no rule.
SYSTEM_READS = (
    Path("/usr"),
    Path("/lib"),
    Path("/lib64"),
    Path("/etc/ld.so.cache"),
    Path("/etc/ssl"),
)

# The Landlock system calls, with the same number on each architecture.
_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1

#: The start of each argument of the launcher that names a folder to read.
READ_OPTION = "--read="

_PR_SET_DUMPABLE = 4
_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2
_SECCOMP_SET_MODE_FILTER = 1


def command(parser: Parser, *argv: str, reads: tuple[Path, ...] = ()) -> list[str]:
    """The command that runs ``argv`` under the limits of ``parser``, where a
    Landlock rule set lets it read each folder of ``reads``."""
    options = [f"{READ_OPTION}{folder}" for folder in reads]
    return [sys.executable, "-I", "-S", __file__, parser, *options, *argv]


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
    and refuses each call above :data:`NEWEST_CALL` with ``ENOSYS``. Then a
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
        _op(_JUMP_AT_LEAST, NEWEST_CALL + 1, 0, 1),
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


def _allowed(allowed: frozenset[AllowedCall], exec_fd: int) -> list[bytes]:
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


def _denied(denied: Mapping[DeniedCall, int], own_pid: int) -> list[bytes]:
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
    for command_call, commands in _REFUSED_COMMANDS.items():
        count = len(commands.refused)
        ops += [
            _op(_JUMP_EQUAL, _X86_64[command_call], 0, count + 3),
            _op(_LOAD_WORD, _arg(commands.argument)),
        ]
        ops += [
            _op(_JUMP_EQUAL, command, count - index, 0)
            for index, command in enumerate(commands.refused)
        ]
        ops += [_op(_RETURN, _ALLOW), _op(_RETURN, _ERRNO | errno.EPERM)]
    for open_call, argument in _OPEN_FLAGS.items():
        ops += [
            _op(_JUMP_EQUAL, _X86_64[open_call], 0, 4),
            _op(_LOAD_WORD, _arg(argument)),
            _op(_JUMP_ANY_BIT, _WRITE_FLAGS, 0, 1),
            _op(_RETURN, _ERRNO | errno.EPERM),
            _op(_RETURN, _ALLOW),
        ]
    for target_call, target in PROCESS_TARGETS.items():
        block = _target_block(target, own_pid)
        ops += [_op(_JUMP_EQUAL, _X86_64[target_call], 0, len(block)), *block]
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


def _libc() -> ctypes.CDLL:
    """The C library, with ``syscall`` that gives a ``long``."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def landlock_answer(found: int, code: int) -> Landlock:
    """The state of the version query that gave ``found``, with the errno
    ``code`` where ``found`` is not an ABI version."""
    if found >= 1:
        return Landlock("on", found)
    return Landlock(_LANDLOCK_STATES.get(code, "unknown"), code)


def landlock() -> Landlock:
    """Ask the kernel of this host for its Landlock ABI version. A host that
    is not Linux has no Landlock."""
    if sys.platform != "linux":
        return Landlock("absent", errno.ENOSYS)
    libc = _libc()
    found = libc.syscall(
        _LANDLOCK_CREATE_RULESET,
        None,
        ctypes.c_size_t(0),
        ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION),
    )
    return landlock_answer(found, ctypes.get_errno())


def _checked(found: int, step: str) -> int:
    """``found``, or :class:`SandboxFault` where the call gave -1."""
    if found < 0:
        code = ctypes.get_errno()
        raise SandboxFault(code, f"Landlock {step}: {os.strerror(code)}")
    return found


def landlock_rules(reads: tuple[Path, ...], binary: Path) -> list[tuple[Path, int]]:
    """Each path of the rule set, with the rights that it lets through: each
    folder of ``reads`` to read, ``binary`` to read and run, and each system
    path of :data:`SYSTEM_READS` that the host has to read and run."""
    rules = [(folder, _LANDLOCK_READ_FILE | _LANDLOCK_READ_DIR) for folder in reads]
    rules.append((binary.resolve(), _LANDLOCK_READ_FILE | _LANDLOCK_EXECUTE))
    for path in SYSTEM_READS:
        if path.is_dir():
            rules.append(
                (path, _LANDLOCK_READ_FILE | _LANDLOCK_READ_DIR | _LANDLOCK_EXECUTE)
            )
        elif path.is_file():
            rules.append((path, _LANDLOCK_READ_FILE | _LANDLOCK_EXECUTE))
    return rules


def landlock_rights(abi: int) -> LandlockRights:
    """The rights that a rule set handles under the Landlock ``abi``: the
    row of :data:`LANDLOCK_RIGHTS` for the ABI, or its newest row for a
    newer ABI."""
    return LANDLOCK_RIGHTS[min(abi, max(LANDLOCK_RIGHTS))]


def errno_name(code: int) -> str:
    """The name of the errno ``code``, or its number where it has no name."""
    return errno.errorcode.get(code, str(code))


def put_on_landlock(reads: tuple[Path, ...], binary: Path) -> None:
    """Put on the Landlock rule set of :func:`landlock_rules` where the
    kernel has Landlock.

    Where the state is ``off``, ``absent`` or ``refused``, it puts on
    nothing. Where the state is ``unknown``, or where the rule set does not
    go on, it raises :class:`SandboxFault`.
    """
    found = landlock()
    match found.state:
        case "off" | "absent" | "refused":
            return
        case "unknown":
            raise SandboxFault(
                found.value,
                f"the Landlock version query gave {errno_name(found.value)}",
            )
        case "on":
            pass
        case _:
            assert_never(found.state)
    rights = landlock_rights(found.value)
    libc = _libc()
    packed = struct.pack("QQQ", *rights)
    attr = ctypes.create_string_buffer(packed, len(packed))
    ruleset = _checked(
        libc.syscall(
            _LANDLOCK_CREATE_RULESET,
            attr,
            ctypes.c_size_t(len(packed)),
            ctypes.c_uint32(0),
        ),
        "create_ruleset",
    )
    try:
        for path, allowed in landlock_rules(reads, binary):
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = ctypes.create_string_buffer(struct.pack("=Qi", allowed, fd))
                _checked(
                    libc.syscall(
                        _LANDLOCK_ADD_RULE,
                        ruleset,
                        _LANDLOCK_RULE_PATH_BENEATH,
                        rule,
                        ctypes.c_uint32(0),
                    ),
                    f"add_rule {path}",
                )
            finally:
                os.close(fd)
        _prctl(_PR_SET_NO_NEW_PRIVS, 1)
        _checked(
            libc.syscall(_LANDLOCK_RESTRICT_SELF, ruleset, ctypes.c_uint32(0)),
            "restrict_self",
        )
    finally:
        os.close(ruleset)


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
    after it in this process. Each argument of :data:`READ_OPTION` before
    the command names a folder that the Landlock rule set lets it read.

    The command gets the environment of the caller. Python's start adds
    ``LC_CTYPE`` under the C locale, so the launcher removes it.
    """
    parser, *rest = argv
    reads = tuple(
        Path(arg.removeprefix(READ_OPTION))
        for arg in itertools.takewhile(lambda arg: arg.startswith(READ_OPTION), rest)
    )
    command = rest[len(reads) :]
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
                if confinement.landlock or reads:
                    raise SandboxFault(
                        errno.EINVAL, "an allow filter takes no Landlock rule set"
                    )
                exec_fd = os.open(command[0], os.O_PATH | os.O_CLOEXEC)
                put_on_filter(confinement, exec_fd)
                os.execve(exec_fd, command, env)
            case "deny":
                if confinement.landlock:
                    put_on_landlock(reads, Path(command[0]))
                put_on_filter(confinement, None)
                os.execve(command[0], command, env)
            case _:
                assert_never(confinement.mode)
    except (OSError, ValueError) as fault:
        print(f"the sandbox of the {parser} cannot start: {fault}", file=sys.stderr)
        raise SystemExit(FAULT_EXIT) from None


if __name__ == "__main__":
    main(sys.argv[1:])
