"""The ledger isolation check, over the file lists of past pull requests, and
the check of changed grants, over the workflow step in a scratch repository.

The passing cases are the shapes of record pull requests #1703 (a test
declaration beside the rows) and #1489 (a report-quality guide beside the
rows). The failing case is the shape of fix pull request #1713, which carried
the row of QA-2026-10-14-03-E2 beside the fix.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from evals.harness.audit import EXPERIMENTS_REL
from evals.harness.grant_changes import GRANTS_DIR, MAX_SUMMARY_BYTES
from evals.harness.ledger_isolation import LEDGER_DIRS, code_beside_ledger
from evals.harness.machine_paths import holds_a_machine_path
from evals.harness.paths import REPO_ROOT
from evals.harness.submit import run_command
from tests.test_five_class_read import check as five_class_read

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ledger.yml"

RECORD_WITH_A_TEST = (
    "evals/experiments/QA-2026-10-14-01.jsonl",
    "evals/experiments/QA-2026-10-14-01.md",
    "evals/experiments/QA-2026-10-14-01/count_on_reference_models.py",
    "tests/test_framework_neutrality.py",
)
RECORD_WITH_A_GUIDE = (
    "evals/experiments/grants/QA-2026-10-14-03.jsonl",
    "evals/experiments/QA-2026-10-14-03.jsonl",
    "docs/agents/report-quality.md",
)
FIX_WITH_A_ROW = (
    "evals/experiments/QA-2026-10-14-03.jsonl",
    "evals/experiments/QA-2026-10-14-03.md",
    "src/katra/capabilities.py",
    "tests/test_capabilities.py",
)


MAINTAINER = five_class_read.MAINTAINER

GRANTS = "evals/experiments/grants"
HELD = f"{GRANTS}/QA-2026-10-14-03.jsonl"

#: The files that the workflow step runs from the base commit.
CHECK_FILES = (
    "evals/harness/__init__.py",
    "evals/harness/ledger_isolation.py",
    "evals/harness/grant_changes.py",
    "evals/harness/machine_paths.py",
    "evals/harness/git_calls.py",
    "evals/harness/printable.py",
    ".github/scripts/five_class_read.py",
)


def _grant(**fields: object) -> str:
    return json.dumps(
        {
            "audit_id": "QA-2026-10-14-03",
            "recorded": "2026-10-14T00:00:00Z",
            "words": "Yes, two dollars",
            "mode": "implement",
            "budget_usd": 2,
            "attempts": 3,
        }
        | fields
    )


class Repo:
    """A repository whose ``main`` holds the check and one grant, and the
    workflow step run over a head commit of it."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "repo"
        self.summary = tmp_path / "summary.md"
        for name in CHECK_FILES:
            self.write(name, (REPO_ROOT / name).read_text(encoding="utf-8"))
        self.write(HELD, _grant() + "\n")
        self.git("init", "-q", "-b", "main")
        self.base = self.commit()

    def git(self, *args: str) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@t")
        return run_command(["git", *who, *args], self.root).strip()

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "a change")
        return self.git("rev-parse", "HEAD")

    def check(
        self,
        author: str = "another",
        base: str | None = None,
        head_owner: str = MAINTAINER,
    ) -> subprocess.CompletedProcess[str]:
        """The step of the workflow, over the commit of the checkout."""
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        step = workflow["jobs"]["isolation"]["steps"][-1]
        runner = Path(tempfile.mkdtemp(dir=self.tmp_path))
        self.summary.write_text("", encoding="utf-8")
        return subprocess.run(
            ["bash", "-c", step["run"]],
            cwd=self.root,
            env={
                "PATH": os.environ["PATH"],
                "RUNNER_TEMP": str(runner),
                "GITHUB_STEP_SUMMARY": str(self.summary),
                "BASE_SHA": base or self.base,
                "HEAD_SHA": self.git("rev-parse", "HEAD"),
                "AUTHOR": author,
                "HEAD_OWNER": head_owner,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def shown(self) -> list[str]:
        """The lines of the grants in the summary."""
        text = self.summary.read_text(encoding="utf-8")
        return text.partition("<pre>\n")[2].partition("\n</pre>")[0].splitlines()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


@pytest.mark.parametrize("paths", [RECORD_WITH_A_TEST, RECORD_WITH_A_GUIDE])
def test_a_record_pull_request_passes(paths: tuple[str, ...]) -> None:
    assert code_beside_ledger(paths) == ()


def test_a_fix_that_carries_a_ledger_row_fails(repo: Repo) -> None:
    assert code_beside_ledger(FIX_WITH_A_ROW) == ("src/katra/capabilities.py",)
    for path in FIX_WITH_A_ROW:
        repo.write(path, "x\n")
    repo.commit()
    assert repo.check(MAINTAINER).returncode == 1


@pytest.mark.parametrize(
    "path",
    [
        "prompts/capabilities.md",
        "evals/prompts/judge.md",
        "frameworks/asvs/critic.md",
        "config/model_tiers.toml",
        "evals/harness/audit.py",
        "evals/verify_corpus.py",
        "webapp/static/first_run.js",
        ".github/workflows/ci.yml",
        "uv.lock",
    ],
)
def test_each_code_path_beside_a_grant_fails(path: str) -> None:
    paths = ("evals/experiments/grants/QA-2026-10-14-03.jsonl", path)
    assert code_beside_ledger(paths) == (path,)


def test_a_path_that_git_quotes_in_a_list_of_lines_is_still_read(repo: Repo) -> None:
    """``git diff`` quotes a non-ASCII path in a list of lines, never under ``-z``."""
    for path in ("evals/experiments/QA-2026-10-14-03.jsonl", "src/café.py"):
        repo.write(path, "x\n")
    repo.commit()
    refused = repo.check(MAINTAINER)
    assert refused.returncode == 1
    assert "src/café.py" in refused.stderr


def test_a_path_in_the_log_holds_no_workflow_command(repo: Repo) -> None:
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", "x\n")
    repo.write("src/a\n::error::b ##[error]c.py", "x\n")
    repo.commit()
    refused = repo.check(MAINTAINER)
    assert refused.returncode == 1
    assert not re.search(r"^\s*::|##\[", refused.stderr, re.MULTILINE)


def _add_a_file(repo: Repo) -> None:
    repo.write(f"{GRANTS}/QA-2026-10-15-01.jsonl", _grant(audit_id="QA-2026-10-15-01"))


def _add_a_row(repo: Repo) -> None:
    repo.write(HELD, f"{_grant()}\n{_grant(budget_usd=9)}\n")


def _change_a_row(repo: Repo) -> None:
    repo.write(HELD, _grant(budget_usd=9) + "\n")


def _rename_the_file(repo: Repo) -> None:
    repo.git("mv", HELD, f"{GRANTS}/QA-2026-10-15-01.jsonl")


def _remove_the_file(repo: Repo) -> None:
    repo.git("rm", "-q", HELD)


def _add_in_another_case(repo: Repo) -> None:
    repo.write(f"{GRANTS.title()}/QA-2026-10-15-01.jsonl", _grant())


def _add_in_a_folded_case(repo: Repo) -> None:
    repo.write("evals/experiments/grant\u017f/QA-2026-10-15-01.jsonl", _grant())


@pytest.mark.parametrize(
    ("change", "shown"),
    [
        (_add_a_file, ["New"]),
        (_add_a_row, ["New"]),
        (_change_a_row, ["Removed", "New"]),
        (_rename_the_file, ["Removed", "New"]),
        (_remove_the_file, ["Removed"]),
        (_add_in_another_case, ["New"]),
        (_add_in_a_folded_case, ["New"]),
    ],
)
def test_only_the_maintainer_changes_a_grant(
    repo: Repo, change: Callable[[Repo], None], shown: list[str]
) -> None:
    """The same change passes for the maintainer, and the summary shows one line
    for each row in both cases."""
    change(repo)
    repo.commit()
    for author, head_owner, status in (
        ("another", MAINTAINER, 1),
        ("", MAINTAINER, 1),
        (MAINTAINER, "another", 1),
        (MAINTAINER, "", 1),
        (MAINTAINER, MAINTAINER, 0),
    ):
        done = repo.check(author, head_owner=head_owner)
        assert done.returncode == status, done.stderr
        assert "Yes, two dollars" not in done.stdout + done.stderr
        lines = repo.shown()
        assert sorted(line.split()[0] for line in lines) == sorted(shown)
        assert all("implement" in line for line in lines)


@pytest.mark.parametrize("name", ["grants", "Grants"])
def test_a_link_in_place_of_the_folder_is_refused(repo: Repo, name: str) -> None:
    if name == "grants":
        repo.git("rm", "-r", "-q", GRANTS)
    link = repo.root / "evals" / "experiments" / name
    link.parent.mkdir(exist_ok=True)
    link.symlink_to("QA-2026-10-14-03")
    repo.commit()
    assert repo.check().returncode == 1


def test_grants_that_do_not_fit_in_the_summary_fail(repo: Repo) -> None:
    """GitHub drops a summary that is too large, and the maintainer would then
    see no line for the grant."""
    repo.write(HELD, f"{_grant()}\n{_grant(words='.' * MAX_SUMMARY_BYTES)}\n")
    repo.commit()
    refused = repo.check(MAINTAINER)
    assert refused.returncode == 1
    assert "do not fit" in refused.stderr


def test_a_pull_request_with_no_grant_change_passes(repo: Repo) -> None:
    """A grant that ``main`` gained since the branch began is no change of the
    pull request."""
    start = repo.base
    _add_a_file(repo)
    main = repo.commit()
    repo.git("checkout", "-q", "-b", "topic", start)
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", "x\n")
    repo.commit()

    assert repo.check(base=main).returncode == 0
    assert repo.summary.read_text("utf-8") == ""


def test_a_changed_grant_is_inert_text_in_the_summary(repo: Repo) -> None:
    """The words of a grant come from the pull request. The summary holds them
    in a ``<pre>`` element, where GitHub looks for no mention, link or formula,
    and no character of them can end that element."""
    words = (
        "a\n::error::b\u202e </pre> <img src=x> [c](https://d.example) `e`"
        " ##[error] @octocat f@g.example $x$ &lt;"
    )
    repo.write(HELD, f"{_grant()}\n{_grant(words=words)}\n{'[' * 9999}\n\x1b[2J\n")
    repo.commit()

    done = repo.check(MAINTAINER)

    assert done.returncode == 0, done.stderr
    assert "::" not in done.stdout
    summary = repo.summary.read_text("utf-8")
    assert summary.startswith("## Changed grants\n\n<pre>\nNew grant in ")
    assert summary.endswith("\n</pre>\n")
    lines = repo.shown()
    assert len(lines) == 3
    for line in lines:
        free = re.sub(r"&#[0-9]+;", "", line)
        assert re.fullmatch(r"[A-Za-z0-9 ,:$()]*", free), free
    text = html.unescape("\n".join(lines))
    assert r"a\n::error::b\u202e </pre> <img src=x> [c](https://d.example)" in text
    assert "@octocat f@g.example $x$ &lt;" in text
    assert text.count("a row that is not a grant") == 2


def test_the_workflow_passes_the_author_through_the_environment() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["isolation"]
    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read"}
    env = job["steps"][-1]["env"]
    assert env["AUTHOR"] == "${{ github.event.pull_request.user.login }}"
    assert env["HEAD_OWNER"] == "${{ github.event.pull_request.head.repo.owner.login }}"
    assert not any("${{" in step.get("run", "") for step in job["steps"])
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def test_code_without_a_ledger_change_passes() -> None:
    assert code_beside_ledger(FIX_WITH_A_ROW[2:]) == ()


def test_the_ledger_folders_are_the_ledger_readers_folders() -> None:
    assert LEDGER_DIRS == (
        EXPERIMENTS_REL.as_posix(),
        (EXPERIMENTS_REL / "grants").as_posix(),
    )
    assert f"{LEDGER_DIRS[1]}/" == GRANTS_DIR


def test_the_workflow_runs_the_base_copy_of_the_check(repo: Repo) -> None:
    """Each file of the head's copy ends with a pass, and the check still
    refuses the grant."""
    _add_a_file(repo)
    for name in CHECK_FILES:
        repo.write(name, "raise SystemExit(0)\n")
    repo.commit()
    refused = repo.check()
    assert refused.returncode == 1
    assert "changes a file of grants" in refused.stderr
    assert len(repo.shown()) == 1


@pytest.mark.parametrize(
    "text",
    [
        '"path": "/tmp/claude-1000/run.json"',
        "/private/tmp/run.json",
        "saved in /var/folders/x1/T/run.json",
        "/private/var/folders/x1/T/run.json",
        "cd /home/alice/katra",
        '"cwd": "/home/alice"',
        "/Users/alice/katra/run.log",
        json.dumps("ran\n/tmp/claude-1000/run.json"),
        json.dumps("a\t/home/alice/katra"),
        json.dumps("\x1b/tmp/claude-1000/run.json", ensure_ascii=False),
        "PATH=/usr/bin:/home/alice/.local/bin",
        "alice@box:/home/alice/katra",
    ],
)
def test_a_path_of_a_developer_machine_is_found(text: str) -> None:
    assert holds_a_machine_path(text)


@pytest.mark.parametrize(
    "text",
    [
        "evals/experiments/QA-2026-10-14-03/run.json",
        "evals/tmp/run.json",
        "/app/src/katra/graph.py",
        "/root/.cache/uv",
        "https://example.com/home/alice/run.json",
        "file:///tmp/run.json",
        "~/.config/stride/tiers.toml",
        "--record /tmp/<experiment>.json",
        "a folder such as /home/<user>/ or /tmp",
    ],
)
def test_a_path_in_the_tree_an_image_or_a_url_is_no_machine_path(text: str) -> None:
    assert not holds_a_machine_path(text)


RECORD = "evals/experiments/QA-2026-10-14-03/run.log"


def test_a_new_record_with_a_machine_path_fails(repo: Repo) -> None:
    """The log names the file and the line, and none of the text of the line."""
    repo.write(RECORD, "started\nread /home/alice/katra/run.json\n")
    repo.commit()
    refused = repo.check(MAINTAINER)
    assert refused.returncode == 1
    assert f"{RECORD}:2" in refused.stderr
    assert "alice" not in refused.stdout + refused.stderr


def test_a_new_record_with_a_path_in_the_tree_passes(repo: Repo) -> None:
    repo.write(RECORD, "read evals/experiments/QA-2026-10-14-03/run.json\n")
    repo.commit()
    assert repo.check(MAINTAINER).returncode == 0


def test_a_machine_path_that_the_base_holds_passes(repo: Repo) -> None:
    """A record keeps what its run wrote: only a new or changed line counts."""
    repo.write(RECORD, "read /tmp/claude-1000/run.json\n")
    main = repo.commit()
    repo.write(RECORD, "read /tmp/claude-1000/run.json\nread run.json\n")
    repo.commit()
    assert repo.check(MAINTAINER, base=main).returncode == 0


def test_a_new_ledger_row_with_a_machine_path_fails(repo: Repo) -> None:
    row = json.dumps({"experiment_id": "QA-2026-10-14-03-E1", "scope": "/tmp/x"})
    repo.write("evals/experiments/QA-2026-10-14-03.jsonl", row + "\n")
    repo.commit()
    refused = repo.check(MAINTAINER)
    assert refused.returncode == 1
    assert "evals/experiments/QA-2026-10-14-03.jsonl:1" in refused.stderr
