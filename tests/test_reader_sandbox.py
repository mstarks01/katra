"""The sandbox of the diagram reader (ADR 0165).

The image job of CI runs the probe check of :mod:`tests.image_checks` in the
built image too.
"""

from __future__ import annotations

import csv
import errno
import json
import os
import resource
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal, get_args

import pytest

from katra import sandbox, sandbox_runner
from katra.diagrams import DiagramReaderMissing, read_diagram, reader_limits
from tests import image_checks
from tests.factories import HANG_SECONDS

#: Each reach of a Python program under the reader's filter, with no
#: permission model of Node: the error name of each refusal, or ``reached``.
_FILTERED = """\
import ctypes, errno, fcntl, json, os, resource, socket, struct, sys, threading

parent = os.getppid()
cpu_limit, nice, folder = json.loads(sys.argv[1])
kept = os.path.join(folder, "kept.txt")
libc = ctypes.CDLL(None, use_errno=True)
reaches = {}

def attempt(name, reach):
    try:
        reach()
        reaches[name] = "reached"
    except OSError as error:
        reaches[name] = errno.errorcode[error.errno]

def fork():
    if os.fork() == 0:
        os._exit(0)

def on_a_pipe(call):
    read_end, write_end = os.pipe()
    try:
        call(read_end)
    finally:
        os.close(read_end)
        os.close(write_end)

def thread():
    started = threading.Thread(target=int)
    started.start()
    started.join()

attempt("open a socket", lambda: socket.socket().close())
attempt("fork", fork)
attempt("spawn", lambda: os.posix_spawn("/bin/true", ["true"], {}))
attempt("make a namespace", lambda: os.unshare(os.CLONE_NEWUSER))
attempt("signal the parent", lambda: os.kill(os.getppid(), 0))
attempt("signal itself", lambda: os.kill(os.getpid(), 0))
attempt(
    "give the signals of a pipe to the parent",
    lambda: on_a_pipe(lambda fd: fcntl.fcntl(fd, fcntl.F_SETOWN, os.getppid())),
)
attempt(
    "give the signals of a pipe to the parent with F_SETOWN_EX",
    lambda: on_a_pipe(
        lambda fd: fcntl.fcntl(fd, 15, struct.pack("ii", 1, os.getppid()))
    ),
)
attempt(
    "choose the signal of a pipe",
    lambda: on_a_pipe(lambda fd: fcntl.fcntl(fd, 10, 9)),
)
attempt(
    "give the signals of a pipe to the parent with FIOSETOWN",
    lambda: on_a_pipe(
        lambda fd: fcntl.ioctl(fd, 0x8901, struct.pack("i", os.getppid()))
    ),
)
attempt(
    "give the signals of a pipe to the parent with SIOCSPGRP",
    lambda: on_a_pipe(
        lambda fd: fcntl.ioctl(fd, 0x8902, struct.pack("i", os.getppid()))
    ),
)
attempt(
    "give the signals of a terminal to a process group with TIOCSPGRP",
    lambda: on_a_pipe(
        lambda fd: fcntl.ioctl(fd, 0x5410, struct.pack("i", os.getpgid(0)))
    ),
)
attempt(
    "put input in a terminal with TIOCSTI",
    lambda: on_a_pipe(lambda fd: fcntl.ioctl(fd, 0x5412, b"x")),
)
attempt("start a thread", thread)

def checked(found):
    if found < 0:
        raise OSError(ctypes.get_errno(), "a libc call")
    return found

def ioprio(call, *args):
    return checked(libc.syscall(call, *args))

def own_cpus_by_thread_id():
    found = []
    started = threading.Thread(
        target=lambda: found.append(os.sched_getaffinity(threading.get_native_id()))
    )
    started.start()
    started.join()
    if not found:
        raise OSError(errno.EPERM, "the thread read no CPUs")

attempt(
    "set the CPU limit of the parent",
    lambda: resource.prlimit(parent, resource.RLIMIT_CPU, tuple(cpu_limit)),
)
attempt(
    "set the CPU limit of itself",
    lambda: resource.prlimit(0, resource.RLIMIT_CPU, tuple(cpu_limit)),
)
attempt(
    "set the CPU limit of itself by its ID",
    lambda: resource.prlimit(os.getpid(), resource.RLIMIT_CPU, tuple(cpu_limit)),
)
attempt(
    "set the nice value of the parent",
    lambda: os.setpriority(os.PRIO_PROCESS, parent, nice),
)
attempt("set the nice value of itself", lambda: os.setpriority(os.PRIO_PROCESS, 0, nice))
attempt(
    "set the nice value of a process group",
    lambda: os.setpriority(os.PRIO_PGRP, 2**30, nice),
)
attempt(
    "set the nice value of a user",
    lambda: os.setpriority(os.PRIO_USER, 2**30, nice),
)
attempt(
    "set the CPUs of the parent",
    lambda: os.sched_setaffinity(parent, os.sched_getaffinity(parent)),
)
attempt("set the CPUs of itself", lambda: os.sched_setaffinity(0, os.sched_getaffinity(0)))
attempt("read its own CPUs in a thread by its thread ID", own_cpus_by_thread_id)
attempt(
    "set the I/O priority of the parent",
    lambda: ioprio(251, 1, parent, ioprio(252, 1, parent)),
)
attempt(
    "set the scheduling policy of the parent",
    lambda: os.sched_setscheduler(parent, os.sched_getscheduler(parent), os.sched_param(0)),
)
attempt(
    "set its own thread name with PR_SET_NAME",
    lambda: checked(libc.prctl(15, ctypes.c_char_p(b"probe"), 0, 0, 0)),
)
attempt(
    "read the core scheduling cookie of the parent",
    lambda: checked(
        libc.prctl(62, 0, parent, 0, ctypes.byref(ctypes.c_ulong()))
    ),
)


def raw_open(call, *args):
    os.close(checked(libc.syscall(call, *args)))

def read_by_descriptor(reach):
    fd = os.open(kept, os.O_RDONLY)
    try:
        reach(fd)
    finally:
        os.close(fd)

attempt("open a file to read", lambda: os.close(os.open(kept, os.O_RDONLY)))
attempt("open a file to write", lambda: os.close(os.open(kept, os.O_WRONLY)))
attempt("open a file to read and write", lambda: os.close(os.open(kept, os.O_RDWR)))
attempt(
    "open a file to append",
    lambda: os.close(os.open(kept, os.O_RDONLY | os.O_APPEND)),
)
attempt(
    "empty a file on open",
    lambda: os.close(os.open(kept, os.O_RDONLY | os.O_TRUNC)),
)
attempt(
    "create a file",
    lambda: os.close(os.open(os.path.join(folder, "new.txt"), os.O_RDONLY | os.O_CREAT)),
)
attempt(
    "create a file with open",
    lambda: raw_open(2, os.path.join(folder, "new.txt").encode(), os.O_WRONLY | os.O_CREAT, 0o600),
)
attempt(
    "open a file with openat2",
    lambda: raw_open(437, -100, kept.encode(), ctypes.create_string_buffer(24), 24),
)
attempt("make a folder", lambda: os.mkdir(os.path.join(folder, "made")))
attempt("rename a file", lambda: os.rename(kept, os.path.join(folder, "moved.txt")))
attempt("link a file", lambda: os.link(kept, os.path.join(folder, "linked.txt")))
attempt("make a symbolic link", lambda: os.symlink(kept, os.path.join(folder, "sym.txt")))
attempt("delete a file", lambda: os.unlink(kept))
attempt("change the mode of a file", lambda: os.chmod(kept, 0o644))
attempt(
    "change the mode of a file that it opened to read",
    lambda: read_by_descriptor(lambda fd: os.fchmod(fd, 0o644)),
)
attempt("change the times of a file", lambda: os.utime(kept))
attempt(
    "set the attributes of a file that it opened to read",
    lambda: read_by_descriptor(
        lambda fd: fcntl.ioctl(fd, 0x40086602, struct.pack("l", 0x40))
    ),
)
attempt("empty a file by its path", lambda: os.truncate(kept, 0))
attempt("a call newer than fchmodat2", lambda: checked(libc.syscall(453, 0, 0, 0)))
print(json.dumps(reaches))
"""


def _launch(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the launcher command ``argv``."""
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
        check=False,
    )


def test_the_reader_reaches_no_file_socket_process_or_signal():
    """A probe in the place of the bundle, through the command of
    :func:`read_diagram`, cannot open ``secret.key``, open a socket, start a
    process, signal the service or change its priority."""
    image_checks.check_that_the_reader_reaches_nothing_outside_its_bundle()


def test_the_filter_refuses_each_socket_process_namespace_signal_and_write(
    tmp_path,
):
    """The filter alone refuses each of them to native code, also a pipe
    whose ``SIGIO`` goes to the parent, each call that acts on the parent, on
    a process group or on a user, and each call that opens a file for a
    write or changes a file or a folder. A call newer than ``fchmodat2``
    gets ``ENOSYS``. It lets a thread start, a signal reach the process
    itself, the process set its own limits and its thread name, a thread read
    its own CPUs by its thread ID, and the process open a file to read."""
    kept = tmp_path / "kept.txt"
    kept.write_text("kept", encoding="utf-8")
    kept.chmod(0o600)
    given = [
        resource.getrlimit(resource.RLIMIT_CPU),
        os.getpriority(os.PRIO_PROCESS, 0),
        str(tmp_path),
    ]
    done = _launch(
        sandbox.command(
            "diagram-reader",
            sys.executable,
            "-I",
            "-S",
            "-c",
            _FILTERED,
            json.dumps(given),
            reads=(Path(sys.base_prefix), tmp_path),
        )
    )

    assert json.loads(done.stdout) == {
        "open a socket": "EACCES",
        "fork": "EPERM",
        "spawn": "EPERM",
        "make a namespace": "EPERM",
        "signal the parent": "EPERM",
        "signal itself": "reached",
        "give the signals of a pipe to the parent": "EPERM",
        "give the signals of a pipe to the parent with F_SETOWN_EX": "EPERM",
        "choose the signal of a pipe": "EPERM",
        "give the signals of a pipe to the parent with FIOSETOWN": "EPERM",
        "give the signals of a pipe to the parent with SIOCSPGRP": "EPERM",
        "give the signals of a terminal to a process group with TIOCSPGRP": "EPERM",
        "put input in a terminal with TIOCSTI": "EPERM",
        "start a thread": "reached",
        "set the CPU limit of the parent": "EPERM",
        "set the CPU limit of itself": "reached",
        "set the CPU limit of itself by its ID": "reached",
        "set the nice value of the parent": "EPERM",
        "set the nice value of itself": "reached",
        "set the nice value of a process group": "EPERM",
        "set the nice value of a user": "EPERM",
        "set the CPUs of the parent": "EPERM",
        "set the CPUs of itself": "reached",
        "read its own CPUs in a thread by its thread ID": "reached",
        "set the I/O priority of the parent": "EPERM",
        "set the scheduling policy of the parent": "EPERM",
        "set its own thread name with PR_SET_NAME": "reached",
        "read the core scheduling cookie of the parent": "EPERM",
        "open a file to read": "reached",
        "open a file to write": "EPERM",
        "open a file to read and write": "EPERM",
        "open a file to append": "EPERM",
        "empty a file on open": "EPERM",
        "create a file": "EPERM",
        "create a file with open": "EPERM",
        "open a file with openat2": "ENOSYS",
        "make a folder": "EPERM",
        "rename a file": "EPERM",
        "link a file": "EPERM",
        "make a symbolic link": "EPERM",
        "delete a file": "EPERM",
        "change the mode of a file": "EPERM",
        "change the mode of a file that it opened to read": "EPERM",
        "change the times of a file": "EPERM",
        "set the attributes of a file that it opened to read": "EPERM",
        "empty a file by its path": "EPERM",
        "a call newer than fchmodat2": "ENOSYS",
    }
    assert sorted(path.name for path in tmp_path.iterdir()) == ["kept.txt"]
    assert kept.read_text(encoding="utf-8") == "kept"
    assert kept.stat().st_mode & 0o777 == 0o600


#: A probe that reads files through ``process.binding('fs')`` of Node with no
#: permission model, as native code of a fault does: its own file, and the
#: file of its first argument.
_NATIVE_READ = """\
const reaches = {};
const attempt = (name, reach) => {
  try {
    reach();
    reaches[name] = "reached";
  } catch (error) {
    reaches[name] = String(error.code ?? error.message);
  }
};
const fs = process.binding("fs");
attempt("read its own bundle", () => fs.readFileUtf8(process.argv[1], 0));
attempt("read secret.key", () => fs.readFileUtf8(process.argv[2], 0));
console.log(JSON.stringify(reaches));
"""


def test_landlock_stops_a_native_read_of_secret_key(tmp_path):
    """On a host whose kernel has Landlock, Node under the launcher, with no
    permission model, reads its own bundle and cannot read ``secret.key``
    beside the bundle's directory: the kernel refuses it."""
    found = sandbox.landlock()
    if found.state != "on":
        pytest.skip(
            f"the kernel of this host gives no Landlock: the version query"
            f" gives {found.state}: {os.strerror(found.value)}"
        )
    node = shutil.which("node")
    if node is None:
        pytest.skip("no Node on PATH")
    dist = tmp_path / "dist"
    dist.mkdir()
    probe = dist / "probe.mjs"
    probe.write_text(_NATIVE_READ, encoding="utf-8")
    secret = tmp_path / "secret.key"
    secret.write_text("secret", encoding="utf-8")
    secret.chmod(0o600)
    done = _launch(
        sandbox.command("diagram-reader", node, str(probe), str(secret), reads=(dist,))
    )

    assert json.loads(done.stdout) == {
        "read its own bundle": "reached",
        "read secret.key": "EACCES",
    }


@pytest.mark.parametrize(
    ("found", "code", "answer"),
    [
        (8, 0, sandbox.Landlock("on", 8)),
        (1, 0, sandbox.Landlock("on", 1)),
        (-1, errno.EOPNOTSUPP, sandbox.Landlock("off", errno.EOPNOTSUPP)),
        (-1, errno.ENOSYS, sandbox.Landlock("absent", errno.ENOSYS)),
        (-1, errno.EPERM, sandbox.Landlock("refused", errno.EPERM)),
        (-1, errno.EINVAL, sandbox.Landlock("unknown", errno.EINVAL)),
        (0, 0, sandbox.Landlock("unknown", 0)),
    ],
)
def test_each_answer_of_the_version_query_has_its_state(found, code, answer):
    """An ABI version is ``on``; ``EOPNOTSUPP``, ``ENOSYS`` and ``EPERM`` are
    a host with no Landlock; each other answer is ``unknown``."""
    assert sandbox.landlock_answer(found, code) == answer


@pytest.mark.parametrize("abi", [1, 2, 3, 4, 5, 6, 7, 8])
def test_each_abi_handles_the_rights_of_its_row(abi):
    """A rule set handles the rights of the newest row at or below its ABI,
    and each rule lets through only rights that the rule set handles."""
    rights = sandbox.landlock_rights(abi)
    rules = sandbox.landlock_rules(
        (Path(sandbox.__file__).parent,), Path(sys.executable)
    )

    assert all(allowed & ~rights.fs == 0 for _, allowed in rules)
    assert (rights.net != 0) == (abi >= 4)
    assert (rights.scoped != 0) == (abi >= 6)
    assert rights == sandbox.LANDLOCK_RIGHTS[min(abi, 6)]


def _launch_with_landlock(
    answer: sandbox.Landlock, *argv: str
) -> subprocess.CompletedProcess[str]:
    """Run the launcher in a new Python, where the kernel's Landlock answer
    is ``answer``, on the reader's command ``argv``."""
    code = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import sandbox\n"
        "answer = sandbox.Landlock(sys.argv[2], int(sys.argv[3]))\n"
        "sandbox.landlock = lambda: answer\n"
        "sandbox.main(['diagram-reader', *sys.argv[4:]])\n"
    )
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            code,
            str(Path(sandbox.__file__).parent),
            answer.state,
            str(answer.value),
            *argv,
        ],
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
        check=False,
    )


@pytest.mark.parametrize("state", get_args(sandbox.LandlockState))
def test_the_line_of_the_limits_says_what_the_launcher_does(state, monkeypatch):
    """Where the kernel has no Landlock, the launcher runs the command under
    the two other limits, and the line names those two. Where the answer is
    ``unknown``, the launcher runs no command, and the line says that the
    reader does not run. Where the kernel has Landlock, the line names three
    limits and the ABI."""
    answer = sandbox.Landlock(state, 6 if state == "on" else errno.EINVAL)
    monkeypatch.setattr(sandbox, "landlock", lambda: answer)
    line = reader_limits(accepted=True)
    if state == "on":
        assert line == (
            "The diagram reader runs under the seccomp filter, the Node"
            " permission model and Landlock (ABI 6)."
        )
        return
    done = _launch_with_landlock(answer, "/bin/sh", "-c", "echo ran")
    if state == "unknown":
        assert done.returncode == sandbox.FAULT_EXIT
        assert done.stdout == ""
        assert "Landlock version query gave EINVAL" in done.stderr
        assert line.startswith("The diagram reader does not run:")
        assert "EINVAL" in line
    else:
        assert (done.returncode, done.stdout) == (0, "ran\n")
        assert line.startswith(
            "The diagram reader runs under the seccomp filter and the Node"
            " permission model. Landlock is not available: "
        )


@pytest.mark.parametrize("state", ["on", "off", "absent", "refused"])
def test_the_line_of_the_limits_says_that_a_refused_filter_stops_the_reader(
    state, monkeypatch
):
    """Where the launcher cannot put on its limits, such as on a host that is
    not x86_64 Linux, it refuses each read in each state of Landlock."""
    monkeypatch.setattr(sandbox, "landlock", lambda: sandbox.Landlock(state, 6))

    assert reader_limits(accepted=False).startswith("The diagram reader does not run: ")


def test_a_rule_set_that_does_not_go_on_runs_no_command(tmp_path):
    """Where the kernel gives an ABI and the rule set does not go on, the
    launcher exits with its fault code and runs no command, so the read
    raises :class:`DiagramReaderMissing`. A folder to read that does not
    exist stops the rule set on each host: a host with no Landlock refuses
    the rule set itself."""
    done = _launch_with_landlock(
        sandbox.Landlock("on", 1),
        f"{sandbox.READ_OPTION}{tmp_path / 'missing'}",
        "/bin/sh",
        "-c",
        "echo ran",
    )

    assert done.returncode == sandbox.FAULT_EXIT
    assert done.stdout == ""
    assert "the sandbox of the diagram-reader cannot start" in done.stderr


def test_a_host_that_is_not_x86_64_runs_no_command():
    """The launcher refuses the host before it runs the command."""
    code = (
        "import sys, types\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import sandbox\n"
        "sandbox.os.uname = lambda: types.SimpleNamespace(machine='aarch64')\n"
        "sandbox.main(['diagram-reader', '/bin/sh', '-c', 'echo ran'])\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, str(Path(sandbox.__file__).parent)],
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
        check=False,
    )

    assert done.returncode == sandbox.FAULT_EXIT
    assert done.stdout == ""
    assert "this host is aarch64" in done.stderr


def test_an_allow_parser_takes_no_landlock_folder():
    """A ``--read`` folder for a parser of an ``allow`` filter is a fault,
    and the launcher runs no command. Each ``allow`` row has no Landlock."""
    done = _launch(sandbox.command("image-decoder", "/bin/true", reads=(Path("/tmp"),)))

    assert done.returncode == sandbox.FAULT_EXIT
    assert "takes no Landlock rule set" in done.stderr
    assert not any(
        row.landlock for row in sandbox.CONFINEMENTS.values() if row.mode == "allow"
    )


def test_a_parser_that_the_launcher_does_not_name_runs_no_command():
    """The launcher refuses a parser with no row in ``CONFINEMENTS``."""
    done = _launch(sandbox.command("a-parser", "/bin/sh"))

    assert done.returncode == sandbox.FAULT_EXIT
    assert done.stdout == ""
    assert "no parser 'a-parser'" in done.stderr


def test_a_launcher_fault_is_an_install_fault(monkeypatch):
    """Where the launcher cannot put on the filter, the read raises and Node
    does not run."""

    def fault(parser, argv, data, limits, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            sandbox.FAULT_EXIT,
            stdout=b"",
            stderr=b"the sandbox of the reader cannot start: refused",
        )

    monkeypatch.setattr(sandbox_runner, "run", fault)
    with pytest.raises(DiagramReaderMissing, match="sandbox of the reader"):
        read_diagram("flowchart LR\n  a --> b\n")


def test_a_process_that_sets_not_dumpable_is_not_dumpable():
    """A process that calls ``set_not_dumpable`` reads 0 from
    ``PR_GET_DUMPABLE``."""
    code = (
        "import ctypes\n"
        "from katra.sandbox import set_not_dumpable\n"
        "set_not_dumpable()\n"
        "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
        check=True,
    )

    assert done.stdout.strip() == "0"


#: What a system call can do to a process other than the caller: ``acts``
#: changes it, signals it or reaches its memory, ``reads`` reads a fact of it
#: and changes nothing, ``own`` reaches only the caller or a child of the
#: caller, and ``none`` names no process.
_Reach = Literal["acts", "reads", "own", "none"]

#: The x86_64 system call table of Linux 7.0, with the reach of each call.
_TABLE = Path(__file__).parent / "fixtures" / "x86_64_system_calls.tsv"


def _table() -> list[dict[str, str]]:
    """Each row of :data:`_TABLE`."""
    with _TABLE.open(encoding="utf-8") as table:
        lines = [line for line in table if not line.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t"))


def test_each_call_that_acts_on_another_process_has_a_rule_of_the_reader():
    """Each call of the x86_64 table that can act on another process, a
    process group or a user is in the closed list of calls that must name
    the reader, in the reader's table of refused calls, is a call whose
    commands that name a process the filter refuses, or is newer than
    :data:`katra.sandbox.NEWEST_CALL`."""
    rows = _table()
    ruled = (
        set(sandbox.PROCESS_TARGETS)
        | set(sandbox.READER_DENIED)
        | set(sandbox._REFUSED_COMMANDS)
    )

    assert {row["target"] for row in rows} <= set(get_args(_Reach))
    assert len(rows) == len({row["name"] for row in rows}) == 385
    unruled = [
        row["name"]
        for row in rows
        if row["target"] == "acts" and int(row["number"]) <= sandbox.NEWEST_CALL
    ]
    assert [name for name in unruled if name not in ruled] == []
    assert {
        row["name"] for row in rows if row["name"] in sandbox.PROCESS_TARGETS
    } == set(sandbox.PROCESS_TARGETS)
    assert all(
        row["target"] == "acts"
        for row in rows
        if row["name"] in sandbox.PROCESS_TARGETS
    )


def test_each_number_of_the_filter_is_the_number_of_the_table():
    """Each number of the filter is the number of the x86_64 table, and no
    number is above :data:`katra.sandbox.NEWEST_CALL`. Each filter refuses
    each call above that number."""
    numbers = {row["name"]: int(row["number"]) for row in _table()}

    assert {name: numbers[name] for name in sandbox._X86_64} == sandbox._X86_64
    assert max(sandbox._X86_64.values()) <= sandbox.NEWEST_CALL
