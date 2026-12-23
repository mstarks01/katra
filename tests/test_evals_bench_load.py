"""The load command runs concurrent analyses offline and reports each one."""

import asyncio
import re

import pytest

from evals.bench import load


def test_the_load_command_completes_a_job_with_findings(capsys):
    """One job with no wait completes with a report that holds findings, so the
    command that `docs/First-Run.md` quotes still runs."""
    assert load.main(["--jobs", "1"]) == 0

    out = capsys.readouterr().out
    (findings,) = re.findall(r": (\d+) findings, report \d+ KiB", out)
    assert int(findings) > 0
    assert "peak" in out


def test_the_load_command_refuses_no_jobs(capsys):
    """``--jobs`` takes one job or more."""
    with pytest.raises(SystemExit):
        load.main(["--jobs", "0"])
    assert "give one job or more" in capsys.readouterr().err


def test_the_critic_stand_in_rules_on_each_replayed_draft():
    """The critic stand-in confirms each draft ID that the package composes, so
    the first pass reconciles and each draft reaches the report."""
    (report,) = asyncio.run(load.measure(1, 0.0)).reports
    (block,) = report.analyses
    replay = load.load_replay(load.CASES[0])

    assert block.unreconciled_rulings == []
    assert len(block.claims) + len(block.rejected_claims) == len(replay.draft_ids)
