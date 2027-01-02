"""The one runner of each parser that :mod:`katra.sandbox` confines.

:func:`katra.diagrams.read_diagram`, :func:`katra.images.decode_image` and
:mod:`katra.rego_rules` call :func:`run`. It runs the parser under the seccomp
launcher, writes the input to its stdin, and keeps its stdout and its stderr up
to the limits of the caller. Past a limit, or past the deadline, it kills the
parser. So a parser that writes without end, or that never ends, cannot fill
the memory of the service.

The runner is a module apart from the launcher: the launcher runs on each
parse with ``-I -S``, and this module imports :mod:`subprocess`, which the
launcher does not need.
"""

from __future__ import annotations

import os
import selectors
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import IO, NamedTuple

from katra import sandbox

__all__ = ["OutputTooLarge", "RunLimits", "run"]

#: The bytes of one write to the parser, or of one read from it.
_CHUNK = 65_536


class RunLimits(NamedTuple):
    """The longest that one parse may take, in seconds, and the most bytes
    that the service keeps of its stdout and of its stderr."""

    seconds: float
    stdout: int
    stderr: int


class OutputTooLarge(Exception):
    """The parser wrote more on stdout or on stderr than its limit lets
    through."""


def run(
    parser: sandbox.Parser | None,
    argv: list[str],
    data: bytes,
    limits: RunLimits,
    *,
    env: Mapping[str, str],
    cwd: Path | None = None,
    reads: tuple[Path, ...] = (),
) -> subprocess.CompletedProcess[bytes]:
    """Run ``argv`` under the limits of ``parser`` with ``data`` on stdin,
    the variables ``env`` and the working directory ``cwd``, and keep its
    output. A Landlock rule set lets it read each folder of ``reads``. With no
    ``parser``, it runs with no limit of the kernel.

    Raises :class:`subprocess.TimeoutExpired` past ``limits.seconds``, and
    :class:`OutputTooLarge` where stdout or stderr goes past its limit.
    Either way the process is killed. An :class:`OSError` of the start
    passes to the caller.
    """
    command = argv if parser is None else sandbox.command(parser, *argv, reads=reads)
    deadline = time.monotonic() + limits.seconds
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=dict(env),
        cwd=cwd,
    ) as child:
        try:
            kept = _exchange(child, data, limits, deadline)
            returncode = child.wait(max(deadline - time.monotonic(), 0))
        finally:
            if child.poll() is None:
                child.kill()
    return subprocess.CompletedProcess(command, returncode, *kept)


def _exchange(
    child: subprocess.Popen[bytes], data: bytes, limits: RunLimits, deadline: float
) -> tuple[bytes, bytes]:
    """Write ``data`` to the stdin of ``child`` and read its stdout and its
    stderr to their ends, up to their limits."""
    stdin, stdout, stderr = _pipes(child)
    out, err = stdout.fileno(), stderr.fileno()
    read = {out: bytearray(), err: bytearray()}
    most = {out: limits.stdout, err: limits.stderr}
    sent = 0
    os.set_blocking(stdin.fileno(), False)
    with selectors.DefaultSelector() as selector:
        selector.register(stdin, selectors.EVENT_WRITE)
        selector.register(out, selectors.EVENT_READ)
        selector.register(err, selectors.EVENT_READ)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(child.args, limits.seconds)
            for key, _ in selector.select(left):
                if key.fd not in read:
                    try:
                        sent += os.write(key.fd, data[sent : sent + _CHUNK])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        sent = len(data)
                    if sent >= len(data):
                        selector.unregister(stdin)
                        stdin.close()
                    continue
                chunk = os.read(key.fd, _CHUNK)
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                read[key.fd] += chunk
                if len(read[key.fd]) > most[key.fd]:
                    raise OutputTooLarge
    return bytes(read[out]), bytes(read[err])


def _pipes(child: subprocess.Popen[bytes]) -> tuple[IO[bytes], IO[bytes], IO[bytes]]:
    """The stdin, the stdout and the stderr of ``child``, which :func:`run`
    opens as pipes."""
    if child.stdin is None or child.stdout is None or child.stderr is None:
        raise ValueError("the parser runs with three pipes")
    return child.stdin, child.stdout, child.stderr
