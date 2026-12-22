"""The one runner of each sandboxed parser: its time and output limits."""

from __future__ import annotations

import subprocess
import time

import pytest

from katra import sandbox_runner
from tests.factories import HANG_SECONDS

#: Limits of a test parser: the hang limit, 4,096 bytes of stdout and 1,024 of stderr.
_LIMITS = sandbox_runner.RunLimits(seconds=HANG_SECONDS, stdout=4_096, stderr=1_024)


def _run(argv: list[str], data: bytes = b"", limits=_LIMITS):
    """Run ``argv`` under the reader's filter with ``limits``."""
    return sandbox_runner.run("diagram-reader", argv, data, limits, env={})


def test_the_run_kills_a_process_past_the_time_limit():
    """The run of a parser ends at the deadline, also for a process that
    writes nothing."""
    started = time.monotonic()

    with pytest.raises(subprocess.TimeoutExpired):
        _run(["/bin/sleep", "90"], limits=_LIMITS._replace(seconds=1))

    assert time.monotonic() - started < HANG_SECONDS


def test_the_run_kills_a_process_that_writes_past_its_limit():
    """A process that writes without end on stdout is killed when its stdout
    goes past the limit."""
    with pytest.raises(sandbox_runner.OutputTooLarge):
        _run(["/usr/bin/yes"])


def test_the_run_kills_a_process_that_writes_past_its_stderr_limit():
    """A process that writes without end on stderr is killed when its stderr
    goes past the limit."""
    with pytest.raises(sandbox_runner.OutputTooLarge):
        _run(["/bin/sh", "-c", "exec /usr/bin/yes >&2"])


def test_the_run_keeps_an_output_at_its_limit():
    """A stdout of exactly the limit is kept whole."""
    done = _run(["/usr/bin/head", "-c", str(_LIMITS.stdout)], bytes(2 * _LIMITS.stdout))

    assert (done.returncode, done.stdout) == (0, bytes(_LIMITS.stdout))


def test_the_run_writes_the_whole_input_and_keeps_the_whole_output():
    data = bytes(range(256)) * 4_000

    done = _run(["/bin/cat"], data, _LIMITS._replace(stdout=len(data)))

    assert (done.returncode, done.stdout, done.stderr) == (0, data, b"")
