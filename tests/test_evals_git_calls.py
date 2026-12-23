"""The one runner of git, over a real repository."""

from __future__ import annotations

import pytest

from evals.harness.git_calls import GitError, git, git_bytes


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "-a file").write_text("text\n", encoding="utf-8")
    git(tmp_path, "add", paths=["-a file"])
    git(tmp_path, "config", "user.name", "Ada Lovelace")
    git(tmp_path, "config", "user.email", "ada@example.test")
    git(tmp_path, "commit", "-q", "--message=-a title")
    return tmp_path


@pytest.mark.parametrize(
    "command", ["diff", "show", "ls-tree", "cat-file", "ls-remote", "push", "fetch"]
)
def test_a_name_that_starts_with_a_hyphen_is_no_option(repo, tmp_path, command):
    options = ["blob"] if command == "cat-file" else []
    with pytest.raises(GitError, match=f"git {command}") as refused:
        git(repo, command, *options, names=["--output=written"])
    # Git read the text as a name that it does not find, and not as an option
    # that it does not know.
    assert "usage:" not in str(refused.value)
    assert "unknown option" not in str(refused.value)
    assert not (tmp_path / "written").exists()


def test_each_kind_of_argument_reaches_git(repo):
    listed = git(repo, "ls-tree", "--name-only", names=["HEAD"], paths=["-a file"])
    assert listed == "-a file\n"
    assert git_bytes(repo, "show", names=["HEAD:-a file"]) == b"text\n"
    assert git(repo, "log", "--format=%s") == "-a title\n"


def test_a_failure_raises_the_error_of_the_caller(repo):
    with pytest.raises(LookupError, match="git show"):
        git(repo, "show", names=["no-such-revision"], raises=LookupError)


def test_a_missing_checkout_is_a_failure_of_the_command(tmp_path):
    with pytest.raises(GitError):
        git(tmp_path / "absent", "status")
