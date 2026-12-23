"""The load command runs concurrent analyses offline and reports each one."""

import re

from evals.bench import load


def test_the_load_command_completes_a_job_with_findings(capsys):
    """One job with no wait completes with a report that holds findings, so the
    command that `docs/First-Run.md` quotes still runs."""
    assert load.main(["--jobs", "1"]) == 0

    out = capsys.readouterr().out
    (findings,) = re.findall(r": (\d+) findings, report \d+ KiB", out)
    assert int(findings) > 0
    assert "peak" in out
