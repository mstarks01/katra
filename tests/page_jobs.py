"""Random jobs on the two question pages, as many as a change needs.

Run ``python -m tests.page_jobs <page>`` from the repository root, with the
``browser`` dependency group that ``docs/Web-App.md`` names. ``<page>`` is a key
of :data:`JOBS`: ``pause`` is the page of a paused analysis, ``report`` is the
page of a report, and ``two-tabs`` opens a paused analysis in two tabs. Each job
does random actions from its seed and compares the page, the stored job and the
run. The drivers in ``tests/test_page_saves.py`` do the work, and CI runs the
few jobs of :data:`JOBS`.

- ``--jobs <n>`` is the number of jobs, 20 where you give none. ``--first <seed>``
  is the first seed, and the seeds follow it.
- ``--processes <n>`` divides the jobs between processes, each with its own
  browser and its own service.
- ``--seed <seed>`` runs one job in place of ``--jobs``, and prints its actions
  and its requests also where it passes.
- ``--load <n>`` keeps ``n`` more processes busy during the jobs. Some faults
  show only on a slow machine.
- ``--scripts <revision>`` serves the page scripts of a revision, such as
  ``origin/main``. The service, the HTML and the styles stay those of the working
  tree, so each job fails where they need a script that the revision does not hold.
- ``--catalog`` serves jobs with an assertion catalog, and ``--width 390`` uses
  the width of a phone.

The last lines give the counts and each failed seed. The exit code is 1 where a
job fails. A seed gives the same actions, but the waits use real time, so a save
can land at another moment and a failure does not always come back.
"""

from __future__ import annotations

import argparse
import io
import json
import multiprocessing
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Literal, NamedTuple

from evals.harness.git_calls import git_bytes
from evals.harness.paths import REPO_ROOT
from tests.suite_part import PYTEST, child_env
from webapp.workspace import MAX_RUNS

#: The page of a paused analysis, the page of a report, and a paused analysis in
#: two tabs.
QuestionPage = Literal["pause", "report", "two-tabs"]

#: The random jobs of each page in one run of the suite.
JOBS: Mapping[QuestionPage, int] = MappingProxyType(
    {"pause": 8, "report": 8, "two-tabs": 4}
)

#: The test that runs the jobs of a batch, by page.
TEST = "tests/test_page_saves.py::test_a_random_job_saves_what_its_page_shows[{}]"

#: Holds the batch that the command gives to :data:`TEST`, as JSON.
BATCH_VAR = "PAGE_JOBS_BATCH"

SCRIPTS = "webapp/static"


@dataclass(frozen=True)
class Batch:
    """The random jobs of one service."""

    jobs: int
    first: int = 0
    width: int = 1280
    catalog: bool = False
    #: The folder of the page scripts, or the folder of the working tree.
    scripts: str | None = None
    #: The file that gets each :class:`Ran`.
    results: str | None = None

    @classmethod
    def given(cls, page: QuestionPage) -> Batch:
        """The batch of the command, or the jobs of the suite."""
        text = os.environ.get(BATCH_VAR)
        return cls(**json.loads(text)) if text else cls(JOBS[page])


class Ran(NamedTuple):
    """One random job after its end."""

    seed: int
    #: The requests that the page sent.
    requests: int = 0
    #: The actions whose control a save that landed took away.
    missed: int = 0
    #: The actions, then the requests, one to a line.
    trace: str = ""
    #: What was wrong, or an empty text.
    problem: str = ""


def seed_batches(whole: Batch, processes: int) -> list[Batch]:
    """The jobs of ``whole``, in batches that keep ``processes`` busy. A
    job in two tabs can stay, and an account holds :data:`MAX_RUNS` jobs."""
    size = min(MAX_RUNS, -(-whole.jobs // processes))
    end = whole.first + whole.jobs
    return [
        replace(whole, first=first, jobs=min(size, end - first))
        for first in range(whole.first, end, size)
    ]


def run_batch(page: QuestionPage, batch: Batch) -> list[Ran]:
    """Run ``batch`` in a pytest process, which gives it the isolation of
    ``tests/conftest.py``."""
    with tempfile.TemporaryDirectory() as folder:
        results = Path(folder) / "results.json"
        given = replace(batch, results=str(results))
        ended = subprocess.run(
            [sys.executable, "-m", "pytest", *PYTEST, TEST.format(page)],
            cwd=REPO_ROOT,
            env=child_env()
            | {"REQUIRE_BROWSER": "1", BATCH_VAR: json.dumps(asdict(given))},
            capture_output=True,
            text=True,
            check=False,
        )
        if results.exists():
            return [Ran(*one) for one in json.loads(results.read_text("utf-8"))]
    problem = f"the batch ran no job:\n{ended.stdout[-3000:]}{ended.stderr[-3000:]}"
    return [Ran(batch.first, problem=problem)]


@contextmanager
def scripts_of(revision: str | None) -> Iterator[str | None]:
    """A folder with the page scripts of ``revision``."""
    if revision is None:
        yield None
        return
    packed = git_bytes(REPO_ROOT, "archive", names=[f"{revision}:{SCRIPTS}"])
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
            archive.extractall(folder, filter="data")
        yield folder


def _spin(parent: int) -> None:
    """Use one CPU until the command ends."""
    while os.getppid() == parent:
        pass


@contextmanager
def busy(processes: int) -> Iterator[None]:
    """Keep ``processes`` CPUs busy."""
    context = multiprocessing.get_context("spawn")
    spinning = [
        context.Process(target=_spin, args=(os.getpid(),), daemon=True)
        for _ in range(processes)
    ]
    for one in spinning:
        one.start()
    try:
        yield
    finally:
        for one in spinning:
            one.terminate()


def _above_zero(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError(f"{text} is not above zero")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    """Run the jobs, print the counts and each failed seed."""
    parser = argparse.ArgumentParser(
        prog="python -m tests.page_jobs", description=__doc__.partition("\n\n")[0]
    )
    parser.add_argument("page", choices=list(JOBS))
    parser.add_argument("--jobs", type=_above_zero, default=MAX_RUNS)
    parser.add_argument("--first", type=int, default=0)
    parser.add_argument("--processes", type=_above_zero, default=1)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--load", type=int, default=0)
    parser.add_argument("--scripts", metavar="REVISION")
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--width", type=int, default=Batch.width)
    args = parser.parse_args(argv)
    one = args.seed is not None

    with (
        scripts_of(args.scripts) as scripts,
        busy(args.load),
        ThreadPoolExecutor(args.processes) as pool,
    ):
        whole = Batch(
            jobs=1 if one else args.jobs,
            first=args.seed if one else args.first,
            width=args.width,
            catalog=args.catalog,
            scripts=scripts,
        )
        parts = seed_batches(whole, args.processes)
        ran = [
            job
            for part in pool.map(lambda batch: run_batch(args.page, batch), parts)
            for job in part
        ]

    failed = [job for job in ran if job.problem]
    for job in ran if one else failed:
        print(f"seed {job.seed}: {job.problem or 'no difference'}\n{job.trace}\n")
    print(
        f"{args.page}: {whole.jobs} jobs from seed {whole.first},"
        f" {sum(job.requests for job in ran)} requests, {len(failed)} failed,"
        f" {sum(job.missed for job in ran)} actions with no control"
    )
    if failed:
        print("Failed seeds:", *(job.seed for job in failed))
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
