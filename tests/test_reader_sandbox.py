"""The sandbox of the diagram reader (ADR 0165).

The image job of CI runs the probe check of :mod:`tests.image_checks` in the
built image too.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from katra import sandbox
from katra.diagrams import DiagramReaderMissing, read_diagram
from tests import image_checks

#: Each reach of a Python program under the reader's filter, with no
#: permission model of Node: the error name of each refusal, or ``reached``.
_FILTERED = """\
import errno, fcntl, json, os, socket, struct, threading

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
attempt("start a thread", thread)
print(json.dumps(reaches))
"""


def _launch(
    *command: str, parser: str = "diagram-reader"
) -> subprocess.CompletedProcess[str]:
    """Run ``command`` under the launcher, as :func:`read_diagram` runs it."""
    return subprocess.run(
        [sys.executable, "-I", "-S", sandbox.__file__, parser, *command],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_the_reader_reaches_no_file_socket_process_or_signal():
    """A probe in the place of the bundle, through the command of
    :func:`read_diagram`, cannot open ``secret.key``, open a socket, start a
    process or signal the service."""
    image_checks.check_that_the_reader_reaches_nothing_outside_its_bundle()


def test_the_filter_refuses_each_socket_process_namespace_and_signal():
    """The filter alone refuses each of them to native code, also a pipe
    whose ``SIGIO`` goes to the parent, and lets a thread start and a signal
    reach the process itself."""
    done = _launch(sys.executable, "-I", "-S", "-c", _FILTERED)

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
        "start a thread": "reached",
    }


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
        timeout=30,
        check=False,
    )

    assert done.returncode == sandbox.FAULT_EXIT
    assert done.stdout == ""
    assert "this host is aarch64" in done.stderr


def test_a_parser_that_the_launcher_does_not_name_runs_no_command():
    """The launcher refuses a parser with no row in ``CONFINEMENTS``."""
    done = _launch("/bin/sh", "-c", "echo ran", parser="a-parser")

    assert done.returncode == sandbox.FAULT_EXIT
    assert done.stdout == ""
    assert "no parser 'a-parser'" in done.stderr


def test_a_launcher_fault_is_an_install_fault(monkeypatch):
    """Where the launcher cannot put on the filter, the read raises and Node
    does not run."""

    def fault(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            sandbox.FAULT_EXIT,
            stdout="",
            stderr="the sandbox of the reader cannot start: refused",
        )

    monkeypatch.setattr(subprocess, "run", fault)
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
        timeout=30,
        check=True,
    )

    assert done.stdout.strip() == "0"
