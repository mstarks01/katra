"""Which pull request gets the short CI run (.github/scripts/short_run.py)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from evals.harness.submit import run_command

SCRIPT = REPO_ROOT / ".github" / "scripts" / "short_run.py"

#: The identity that git needs for a commit.
WHO = ("-c", "user.name=t", "-c", "user.email=t@t")


def _head(repo: Path) -> str:
    return run_command(["git", "rev-parse", "HEAD"], repo).strip()


def _commit(repo: Path) -> str:
    run_command(["git", "add", "--all"], repo)
    run_command(["git", *WHO, "commit", "--allow-empty", "-m", "c"], repo)
    return _head(repo)


def _write(repo: Path, *names: str) -> str:
    """The commit that adds a line to each file of ``names``."""
    for name in names:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write("line\n")
    return _commit(repo)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    run_command(["git", "init", "-b", "main", str(tmp_path)], tmp_path)
    _write(tmp_path, "docs/research/old.md", "src/module.py")
    return tmp_path


def _answer(repo: Path, base: str, head: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), base, head],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("names", "short"),
    [
        (["docs/research/new.md", "docs/research/data/rows.csv"], "true"),
        (["docs/research/new.md", "src/module.py"], "false"),
        (["docs/research/new.md", ".github/workflows/ci.yml"], "false"),
        (["docs/guide.md"], "false"),
        (["docs/research"], "false"),
        (["docs/research.md"], "false"),
        (["docs/researches/new.md"], "false"),
        (["evals/docs/research/new.md"], "false"),
        (["docs/research/a\ndocs/research/b.md"], "true"),
        (["x\ndocs/research/new.md"], "false"),
        (['"docs/research/new.md'], "false"),
        (["docs/research/new.md", "src/$(echo docs)\n.py"], "false"),
        ([], "false"),
    ],
)
def test_only_a_change_inside_the_research_records_is_short(repo, names, short):
    """Each changed path is under ``docs/research/``, and there is at least one."""
    if "docs/research" in names:
        (repo / "docs/research/old.md").unlink()
        (repo / "docs/research").rmdir()
    base = _head(repo)
    done = _answer(repo, base, _write(repo, *names))
    assert (done.returncode, done.stdout) == (0, f"{short}\n")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("src/module.py", "docs/research/module.py"),
        ("docs/research/old.md", "docs/old.md"),
    ],
)
def test_a_rename_counts_both_names(repo, old, new):
    base = _head(repo)
    run_command(["git", "mv", old, new], repo)
    assert _answer(repo, base, _commit(repo)).stdout == "false\n"


def test_a_commit_that_git_cannot_read_gives_no_answer(repo):
    """The workflow turns a failed script into the full run."""
    done = _answer(repo, "0" * 40, _head(repo))
    assert done.returncode != 0
    assert done.stdout == ""


def test_a_change_that_only_the_merge_makes_is_read(repo):
    """The head joins two commits of ``main`` and drops the change of one, so the
    two branches have two merge bases. The workflow compares the merge commit
    with its first parent, in a checkout of two commits."""
    old = _head(repo)
    run_command(["git", "checkout", "-b", "side"], repo)
    fixed = _write(repo, "src/module.py")
    run_command(["git", "checkout", "-b", "other", old], repo)
    other = _write(repo, "docs/guide.md")
    run_command(["git", "checkout", "main"], repo)
    run_command(["git", "merge", "--ff-only", other], repo)
    run_command(["git", *WHO, "merge", "--no-edit", fixed], repo)
    base = _head(repo)
    run_command(["git", "checkout", "-b", "change", other], repo)
    run_command(["git", *WHO, "merge", "--no-edit", "-s", "ours", fixed], repo)
    head = _write(repo, "docs/research/new.md")
    run_command(["git", "checkout", "main"], repo)
    run_command(["git", *WHO, "merge", "--no-ff", "--no-edit", head], repo)

    assert "2 merge bases" in _answer(repo, base, head).stderr, "the premise"
    checkout = repo / "checkout"
    run_command(["git", "clone", "--depth=2", repo.as_uri(), str(checkout)], repo)
    assert _answer(checkout, "HEAD^1", "HEAD").stdout == "false\n"
