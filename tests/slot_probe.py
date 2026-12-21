"""DIAGNOSTIC ONLY (draft PR, never merges): dump every thread of a slot test
that comes near its time limit.

``armed(name, limit)`` arms two probes:

* ``faulthandler.dump_traceback_later`` every ``REPEAT_SECONDS``, whose
  watchdog thread needs no GIL, so it fires on time even where a thread holds
  the GIL;
* Python timers, at ``EARLY_SECONDS`` and ``LEAD_SECONDS`` before
  ``limit``, which write the CPU time of the main thread and the process,
  the host steal time, the state of each ``aiosqlite`` worker thread, the
  live thread count and the longest GC pause of the test. The lateness of a
  timer against its due time is the time that it waited for the GIL.

Each file goes to ``KATRA_SLOT_DUMP_DIR``. A test that ends in time leaves no
file.
"""

from __future__ import annotations

import faulthandler
import gc
import os
import re
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: How long before the limit the probes fire.
LEAD_SECONDS = 0.5
#: How often faulthandler dumps the threads of a run that has not ended.
REPEAT_SECONDS = 0.75
#: When the early Python timer fires, in seconds from the start.
EARLY_SECONDS = 1.0
#: How many times each slot test runs.
REPEATS = int(os.environ.get("KATRA_SLOT_REPEATS", "80"))


def _dump_dir() -> Path:
    folder = Path(os.environ.get("KATRA_SLOT_DUMP_DIR", tempfile.gettempdir()))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _cpu_ticks(path: str) -> int:
    """The user and system clock ticks in a ``/proc`` stat file."""
    try:
        fields = Path(path).read_text().rsplit(")", 1)[1].split()
    except OSError:
        return -1
    return int(fields[11]) + int(fields[12])


def _steal() -> int:
    """The steal ticks of all CPUs: time that the host gave to another guest."""
    return int(Path("/proc/stat").read_text().split()[8])


def _worker_states() -> list[str]:
    """How many aiosqlite worker threads sit at each line, and the job of each
    worker that is not at the most common line (the idle wait)."""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    workers = []
    for ident, top in sys._current_frames().items():
        frame = top
        while frame is not None and frame.f_code.co_name != (
            "_connection_worker_thread"
        ):
            frame = frame.f_back
        if frame is not None:
            workers.append((ident, frame, top))
    lines = Counter(frame.f_lineno for _, frame, _ in workers)
    states = [f"  {count} workers at line {line}" for line, count in lines.items()]
    idle = lines.most_common(1)[0][0] if lines else None
    for ident, frame, top in workers:
        if frame.f_lineno != idle:
            job = frame.f_locals.get("function")
            where = f"{top.f_code.co_filename}:{top.f_lineno} {top.f_code.co_name}"
            states.append(
                f"  busy {names.get(ident, ident)} line {frame.f_lineno},"
                f" now in {where}: {job!r:.300}"
            )
    return states


@contextmanager
def armed(name: str, limit: float) -> Iterator[None]:
    """Run the body with both probes armed for a test of ``limit`` seconds."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name)[-150:]
    path = _dump_dir() / f"slot-{os.getpid()}-{time.time_ns()}-{safe}.txt"
    pauses: list[float] = []
    begun: dict[str, float] = {}

    collections: list[tuple[int, float, float]] = []

    def on_gc(phase: str, info: dict) -> None:
        now = time.perf_counter()
        if phase == "start":
            begun["t"] = now
        elif "t" in begun:
            pauses.append(now - begun["t"])
            if now - begun["t"] >= 0.05:
                collections.append(
                    (info["generation"], begun["t"] - start, now - begun["t"])
                )
            del begun["t"]

    start = time.perf_counter()
    due = limit - LEAD_SECONDS
    main_stat = f"/proc/self/task/{threading.get_native_id()}/stat"
    ticks = {"main": _cpu_ticks(main_stat), "proc": _cpu_ticks("/proc/self/stat")}
    steal = _steal()

    def report(when: float) -> None:
        late = time.perf_counter() - start - when
        lines = [
            f"=== {name} at {when:.1f} s",
            f"python timer {late:.3f} s late (its wait for the GIL)",
            f"threads alive {threading.active_count()}",
            (
                f"cpu ticks since start (1 tick = 10 ms): main thread"
                f" {_cpu_ticks(main_stat) - ticks['main']}, process"
                f" {_cpu_ticks('/proc/self/stat') - ticks['proc']}, host steal"
                f" {_steal() - steal}"
            ),
            f"load {Path('/proc/loadavg').read_text().strip()}",
            f"gc pauses {len(pauses)}, longest {max(pauses, default=0):.3f} s",
            f"gc in progress since {begun['t'] - start:.3f} s"
            if "t" in begun
            else "no gc in progress",
            f"gc counts {gc.get_count()}",
            "aiosqlite workers:",
            *_worker_states(),
            "",
        ]
        with path.open("a") as out:
            out.write("\n".join(lines))

    with path.open("w") as dump:
        gc.callbacks.append(on_gc)
        faulthandler.dump_traceback_later(REPEAT_SECONDS, repeat=True, file=dump)
        timers = [
            threading.Timer(when, report, (when,)) for when in (EARLY_SECONDS, due)
        ]
        for timer in timers:
            timer.daemon = True
            timer.start()
        try:
            yield
        finally:
            for timer in timers:
                timer.cancel()
            faulthandler.cancel_dump_traceback_later()
            gc.callbacks.remove(on_gc)
            took = time.perf_counter() - start
    if path.stat().st_size == 0:
        path.unlink()
    else:
        slow = ", ".join(
            f"gen {gen} at {at:.3f} s for {length:.3f} s"
            for gen, at, length in collections
        )
        with path.open("a") as out:
            out.write(f"test body took {took:.3f} s\n")
            out.write(f"collections of 50 ms or more: {slow or 'none'}\n")
            out.write(f"heap objects {len(gc.get_objects())}, stats {gc.get_stats()}\n")
