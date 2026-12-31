"""No git configuration hides a submodule entry from a reader that lists changed
paths or asks whether a checkout is clean.

``ignore = all`` in ``.gitmodules``, ``submodule.<name>.ignore`` and
``diff.ignoreSubmodules`` each tell ``git diff`` to leave out a submodule entry.
Each reader here overrides them, and runs over a scratch repository.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from evals.harness import audit, provenance, submit
from tests import source_tree
from tests.test_five_class_read import SCRIPT
from tests.test_ledger_isolation import Repo

pytestmark = pytest.mark.lint

LINK = "src/s"
MODULE = f'[submodule "s"]\n\tpath = {LINK}\n\turl = https://example.com/s\n'

#: Each way to hide the entry: the text of ``.gitmodules`` on ``main``, and the
#: arguments of ``git config``.
HIDDEN_BY = {
    "gitmodules": (f"{MODULE}\tignore = all\n", ()),
    "submodule-configuration": (MODULE, ("submodule.s.ignore", "all")),
    "diff-configuration": (MODULE, ("diff.ignoreSubmodules", "all")),
}


def _link(repo: Repo, commit: str) -> None:
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{commit},{LINK}")


@pytest.fixture(params=HIDDEN_BY)
def hidden_by(request) -> tuple[str, tuple[str, ...]]:
    return HIDDEN_BY[request.param]


@pytest.fixture(params=["new", "changed"])
def repo(request, tmp_path, monkeypatch, hidden_by) -> Repo:
    """A repository whose index holds a new or a changed submodule entry, which
    ``hidden_by`` hides."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    modules, configuration = hidden_by
    made = Repo(tmp_path)
    made.write(".gitmodules", modules)
    for table in ("prompt_outcomes.toml", "held_wording.toml"):
        made.write(f".github/scripts/{table}", "")
    # Without the folder, "git add" removes the entry.
    (made.root / LINK).mkdir(parents=True)
    if request.param == "changed":
        _link(made, made.base)
    made.base = made.commit()
    if configuration:
        made.git("config", *configuration)
    _link(made, made.base)
    return made


def _script(repo: Repo, name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT.with_name(name)), repo.base, "HEAD"],
        cwd=repo.root,
        env={**os.environ, "PR_BODY": ""},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_hidden_entry_in_a_code_path_needs_the_five_class_read(repo):
    repo.commit()
    done = _script(repo, "five_class_read.py")
    assert done.returncode == 1
    assert "## Five-class read" in done.stderr


def test_a_hidden_entry_beside_a_ledger_row_is_refused(repo):
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", "x\n")
    repo.commit()
    done = repo.check()
    assert done.returncode == 1
    assert LINK in done.stderr


def test_a_hidden_entry_beside_a_research_record_gives_the_full_run(repo):
    repo.write("docs/research/new.md", "x\n")
    repo.commit()
    done = _script(repo, "short_run.py")
    assert (done.returncode, done.stdout) == (0, "false\n")


def test_a_hidden_entry_is_a_path_of_a_candidate_change(repo):
    """The check of the protected paths reads this list."""
    repo.commit()
    assert audit.paths_between(repo.base, "HEAD", repo.root) == (LINK,)


def test_a_hidden_entry_is_a_path_of_a_submission(repo):
    """The check for a path outside a submission reads this list."""
    repo.git("update-ref", f"refs/remotes/{submit.BASE_REF}", repo.base)
    repo.commit()
    assert submit.changed_paths(repo.root) == [LINK]


def test_a_hidden_entry_is_a_change_since_the_revision_of_a_ledger_row(repo):
    """The staleness of a row reads this list."""
    repo.commit()
    assert audit.changed_since(repo.base, repo.root) == (LINK,)


def test_a_hidden_entry_is_a_changed_file_of_a_narrowed_run(repo, monkeypatch):
    """The lints of a change read this list."""
    monkeypatch.setattr(source_tree, "REPO_ROOT", repo.root)
    # The answer is cached by revision, and two scratch repositories can share one.
    read = source_tree.changed_files.__wrapped__
    assert read(repo.base) == {LINK}


def test_a_checkout_with_a_hidden_entry_is_not_clean(repo):
    """A run record and an artifact say whether the checkout is clean."""
    assert provenance.checkout_state(repo.root) == (repo.base, False)
