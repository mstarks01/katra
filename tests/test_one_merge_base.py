"""Each check of a pull request starts from the one merge base of its commits,
and refuses a pull request that has another number of them.

``merge_base`` in ``.github/scripts/five_class_read.py`` holds the rule. The
"Five-class read" check and each check of the ``Ledger`` workflow run here over
one history in a scratch repository.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests.test_five_class_read import SCRIPT
from tests.test_ledger_isolation import GRANTS, HELD, RECORD, Repo

pytestmark = pytest.mark.lint

CODE = "src/x.py"
MACHINE_LINE = "read /tmp/claude-1000/run.json\n"

#: The dates of the two merge bases. Git orders merge bases by the date.
OLD, NEW = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"


@pytest.fixture(autouse=True)
def _no_git_configuration_of_the_machine(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path) -> Repo:
    made = Repo(tmp_path)
    made.write(CODE, "old\n")
    made.write(RECORD, MACHINE_LINE)
    made.base = made.commit()
    return made


def _five_class(repo: Repo, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), base, "HEAD"],
        cwd=repo.root,
        env={**os.environ, "PR_BODY": ""},
        capture_output=True,
        text=True,
        check=False,
    )


def _ledger(repo: Repo, base: str) -> subprocess.CompletedProcess[str]:
    return repo.check(author="another", base=base)


def _two_merge_bases(repo: Repo, monkeypatch, path: str, text: str, dates) -> str:
    """The tip of ``main``. The checkout is the head of a branch that merged a
    commit of ``main`` and dropped its change of ``path`` to ``text``. ``dates``
    are the dates of that commit and of the other merge base."""
    changed, other = dates
    monkeypatch.setenv("GIT_COMMITTER_DATE", changed)
    repo.write(path, text)
    fix = repo.commit()
    repo.git("checkout", "-q", "-b", "feature", repo.base)
    monkeypatch.setenv("GIT_COMMITTER_DATE", other)
    repo.write("note.md", "x\n")
    side = repo.commit()
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--no-edit", side)
    main = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "feature")
    repo.git("merge", "-q", "--no-edit", "-s", "ours", fix)
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", "x\n")
    repo.commit()
    return main


@pytest.mark.parametrize("dates", [(OLD, NEW), (NEW, OLD)], ids=["older", "newer"])
@pytest.mark.parametrize(
    ("check", "path", "text"),
    [
        pytest.param(_five_class, CODE, "new\n", id="five-class"),
        pytest.param(_ledger, CODE, "new\n", id="code-beside-ledger"),
        pytest.param(_ledger, HELD, "{}\n", id="grant"),
        pytest.param(_ledger, RECORD, "read run.json\n", id="machine-path"),
    ],
)
def test_two_merge_bases_are_refused(repo, monkeypatch, check, path, text, dates):
    """The refusal does not depend on which merge base is newer."""
    main = _two_merge_bases(repo, monkeypatch, path, text, dates)
    done = check(repo, main)
    assert done.returncode == 1, done.stdout
    assert "2 merge bases" in done.stderr
    assert "Rebase" in done.stderr


@pytest.mark.parametrize("check", [_five_class, _ledger])
def test_no_merge_base_is_refused(repo, check):
    repo.git("checkout", "-q", "--orphan", "feature")
    repo.commit()
    done = check(repo, repo.base)
    assert done.returncode == 1
    assert "0 merge bases" in done.stderr


@pytest.mark.parametrize("check", [_five_class, _ledger])
@pytest.mark.parametrize("merged", [False, True], ids=["plain", "merged-main"])
def test_a_branch_with_one_merge_base_passes(repo, check, merged):
    """A change that only ``main`` holds is no change of the pull request."""
    repo.write(CODE, "new\n")
    repo.write(f"{GRANTS}/QA-2026-10-15-01.jsonl", "{}\n")
    main = repo.commit()
    repo.git("checkout", "-q", "-b", "feature", repo.base)
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", "x\n")
    repo.commit()
    if merged:
        repo.git("merge", "-q", "--no-edit", main)
    done = check(repo, main)
    assert done.returncode == 0, done.stderr
