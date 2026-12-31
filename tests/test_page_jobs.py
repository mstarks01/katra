"""The command that runs random jobs on the question pages (:mod:`tests.page_jobs`)."""

from __future__ import annotations

import pytest

from tests import page_jobs, test_browser
from tests.page_jobs import Batch, Ran, seed_batches
from webapp.workspace import MAX_RUNS

browser = test_browser.browser


@pytest.mark.parametrize(
    ("jobs", "processes", "sizes"),
    [(6, 4, [2, 2, 2]), (1, 4, [1]), (90, 2, [20, 20, 20, 20, 10])],
)
def test_the_batches_run_each_seed_once(jobs, processes, sizes):
    parts = seed_batches(Batch(jobs, first=100), processes)
    assert [part.jobs for part in parts] == sizes
    seeds = [
        seed for part in parts for seed in range(part.first, part.first + part.jobs)
    ]
    assert seeds == list(range(100, 100 + jobs))
    assert max(sizes) <= MAX_RUNS


def test_a_failed_job_ends_the_command_with_1(monkeypatch, capsys):
    def run_batch(page, batch):
        wrong = "the page shows no" if batch.first == 7 else ""
        return [Ran(batch.first, 3, 1, f"actions of {batch.first}", wrong)]

    monkeypatch.setattr(page_jobs, "run_batch", run_batch)
    command = ["pause", "--jobs", "4", "--first", "5", "--processes", "4"]
    assert page_jobs.main(command) == 1
    said = capsys.readouterr().out
    assert "seed 7: the page shows no\nactions of 7" in said
    assert "actions of 6" not in said
    assert "4 jobs from seed 5, 12 requests, 1 failed, 4 actions" in said
    assert said.endswith("Failed seeds: 7\n")


def test_one_seed_runs_again_with_its_actions(browser, capsys):
    """The command reaches the driver through pytest, on the scripts of a
    revision."""
    assert page_jobs.main(["pause", "--seed", "3", "--scripts", "HEAD"]) == 0
    said = capsys.readouterr().out
    assert "seed 3: no difference\n" in said
    assert "\nstart\n" in said
    assert "pause: 1 jobs from seed 3" in said


def test_a_batch_that_runs_no_job_fails(monkeypatch):
    monkeypatch.setattr(page_jobs, "TEST", "tests/test_page_saves.py::no_test[{}]")
    (ran,) = page_jobs.run_batch("pause", Batch(1, first=9))
    assert ran.seed == 9
    assert "the batch ran no job" in ran.problem


def test_the_page_scripts_of_the_folder_replace_those_of_the_tree(
    browser, tmp_path, monkeypatch
):
    """A folder with no script stops the page."""
    monkeypatch.setenv("BROWSER_TIMEOUT_MS", "1000")
    (ran,) = page_jobs.run_batch("pause", Batch(1, scripts=str(tmp_path)))
    assert "Timeout 1000ms" in ran.problem
