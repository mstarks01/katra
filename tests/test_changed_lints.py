"""The command of :mod:`tests.changed_lints`: which lints a change runs in full,
and what the command says of the others."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from evals.harness.paths import REPO_ROOT
from tests import changed_lints
from tests.changed_lints import (
    CHANGED_SINCE_VAR,
    narrowed_env,
    reads_a_change,
)
from tests.suite_part import PARENT_RUN_VARS, PYTEST

ONE_READER = REPO_ROOT / "tests" / "test_one_reader_lints.py"


@pytest.fixture(autouse=True)
def _restored_environment(monkeypatch):
    """``main`` pops the variables that would narrow its runs; monkeypatch
    records each one first, so the next test sees the environment it had."""
    for var in (CHANGED_SINCE_VAR, *PARENT_RUN_VARS):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    ("changed", "names", "whole"),
    [
        ("tests/test_one_reader_lints.py", (), True),
        ("tests/source_tree.py", (), True),
        ("tests/test_five_class_read.py", (), True),
        (".github/scripts/held_wording.toml", (), True),
        ("src/katra/authorization.py", ("katra.authorization.PERMISSIONS",), True),
        ("src/katra/authorization.py", ("katra.authorization.other",), False),
        ("pyproject.toml", (), False),
        ("docs/Web-App.md", (), False),
    ],
)
def test_a_lint_whose_rule_comes_from_a_change_runs_in_full(changed, names, whole):
    """The rule comes from the module, a test module that it imports, a name of
    the project that it imports, and a table that one of them opens."""
    assert reads_a_change(ONE_READER, {changed}, names) is whole


def test_a_changed_name_is_one_whose_definition_differs(monkeypatch):
    """An edit of one definition leaves the others of its module as they were."""
    name = "src/katra/authorization.py"
    now = (REPO_ROOT / name).read_text("utf-8")
    assert "\nPERMISSIONS" in now
    monkeypatch.setattr(changed_lints, "changed_files", lambda since: {name})
    monkeypatch.setattr(changed_lints, "merge_base", lambda since: "base")
    monkeypatch.setattr(
        changed_lints,
        "text_at",
        lambda commit, name: now.replace("\nPERMISSIONS", "\nOLD") + "\ngone = 1\n",
    )

    assert changed_lints.changed_names("since") == {
        "katra.authorization",
        "katra.authorization.PERMISSIONS",
        "katra.authorization.OLD",
        "katra.authorization.gone",
    }


def test_each_per_file_test_holds_on_a_part_of_the_tree():
    """A ``per_file`` test that needs a file outside the change, such as the one
    reader of a rule, would fail for each change that leaves the file out. On a
    clean checkout the change is empty, which leaves out each file."""
    per_file = subprocess.run(
        [sys.executable, "-m", "pytest", *PYTEST, "-m", "per_file"]
        + [str(lint) for lint in changed_lints.lint_modules()],
        cwd=REPO_ROOT,
        env=narrowed_env("HEAD"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert per_file.returncode == 0, per_file.stdout


@pytest.mark.parametrize(
    ("narrowed", "whole", "failed"), [(0, 0, 0), (1, 0, 1), (0, 1, 1)]
)
def test_the_command_names_each_lint_that_it_leaves_out(
    narrowed, whole, failed, monkeypatch, capsys
):
    """The output names each lint with a test that did not run over the whole
    tree, and a failure of each of the two runs fails the command. A value of the
    variable in the shell narrows nothing."""
    monkeypatch.setenv(CHANGED_SINCE_VAR, "HEAD")
    monkeypatch.setattr(changed_lints, "changed_files", lambda since: frozenset())
    monkeypatch.setattr(changed_lints, "changed_names", lambda since: frozenset())
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_: subprocess.CompletedProcess(command, narrowed),
    )
    ran = []
    monkeypatch.setattr(pytest, "main", lambda args: ran.extend(args) or whole)

    assert changed_lints.main([]) == failed
    said = capsys.readouterr().out
    deselected = " ".join(arg for arg in ran if arg.startswith("--deselect"))
    in_part = {
        lint.name
        for lint in changed_lints.lint_modules()
        if str(lint) not in ran or f"/{lint.name}::" in deselected
    }
    assert {"test_dead_code_lints.py", "test_license_lints.py"} <= in_part
    assert in_part == {
        line.split(":")[0].strip()
        for line in said.splitlines()
        if line.startswith("  test_")
    }
    assert "  test_dead_code_lints.py: no test" in said
    changed_only = "its per_file tests, over the changed files only"
    assert f"  test_one_reader_lints.py: {changed_only}\n" in said
    assert f"  test_license_lints.py: {changed_only}, and each other test" in said
    assert ("No failure in the lints that ran." in said) is not failed


def test_a_change_of_each_lint_starts_no_narrowed_run(monkeypatch):
    """The narrowed run has no test to name then, and pytest with no name runs
    the whole suite."""
    monkeypatch.setattr(
        changed_lints, "changed_files", lambda since: {"tests/source_tree.py"}
    )
    monkeypatch.setattr(changed_lints, "changed_names", lambda since: frozenset())
    monkeypatch.setattr(
        changed_lints, "reads_a_change", lambda lint, changed, names: True
    )
    started = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **_: started.append(args))
    monkeypatch.setattr(pytest, "main", lambda args: 0)

    assert changed_lints.main([]) == 0
    assert started == []


def test_each_pytest_run_of_the_command_takes_no_part_from_the_shell(monkeypatch):
    """A pytest run of the command, in its own process or in the command's,
    takes no variable of the CI part or of the xdist worker from the shell, so
    it runs each test that it names and writes no part's IDs."""
    for var in PARENT_RUN_VARS:
        monkeypatch.setenv(var, "0/3")
    monkeypatch.setattr(changed_lints, "changed_files", lambda since: frozenset())
    monkeypatch.setattr(changed_lints, "changed_names", lambda since: frozenset())
    envs = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, env, **_: (
            envs.append(env) or subprocess.CompletedProcess(command, 0)
        ),
    )
    monkeypatch.setattr(pytest, "main", lambda args: envs.append(dict(os.environ)) or 0)

    assert changed_lints.main(["HEAD"]) == 0
    assert [env.get(CHANGED_SINCE_VAR) for env in envs] == ["HEAD", None]
    names = {"KATRA_TEST_SHARD", "KATRA_TEST_SHARD_IDS", "PYTEST_XDIST_WORKER"}
    assert [names & env.keys() for env in envs] == [set(), set()]


#: The lints that take the parser and have no ``per_file`` test, so each gives
#: one verdict over the Python of the whole tree.
WHOLE_TREE_VERDICTS = (
    "test_bare_name_lints.py",
    "test_dead_code_lints.py",
    "test_default_lints.py",
    "test_duplicate_body_lints.py",
    "test_one_reader_claims.py",
    "test_vocabulary_lints.py",
)


@pytest.mark.parametrize(
    ("changed", "whole"),
    [("src/katra/authorization.py", True), ("docs/Web-App.md", False)],
)
def test_a_lint_of_one_verdict_over_the_tree_runs_in_full_on_a_python_change(
    changed, whole, monkeypatch
):
    """A lint that takes the parser and has no ``per_file`` test gives one
    verdict over the Python of the whole tree. The command runs it in full where
    a Python file changed, and leaves it out where none did. A lint with a
    ``per_file`` test runs only those tests over the changed files."""
    monkeypatch.setattr(changed_lints, "changed_files", lambda since: {changed})
    monkeypatch.setattr(changed_lints, "changed_names", lambda since: frozenset())
    narrowed = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_: (
            narrowed.extend(command) or subprocess.CompletedProcess(command, 0)
        ),
    )
    ran = []
    monkeypatch.setattr(pytest, "main", lambda args: ran.extend(args) or 0)

    assert changed_lints.main([]) == 0
    for name in WHOLE_TREE_VERDICTS:
        assert (str(REPO_ROOT / "tests" / name) in ran) is whole, name
    assert str(ONE_READER) not in ran
    per_file = changed_lints._per_file_tests(ONE_READER)
    assert per_file
    assert set(per_file) <= set(narrowed)
