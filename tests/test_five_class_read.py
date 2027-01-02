"""The five-class read check, driven over real commits and pull request bodies."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tomllib
from fnmatch import fnmatchcase
from itertools import permutations
from pathlib import Path
from typing import Any, Literal, get_args

import pytest

from evals.harness.paths import REPO_ROOT
from evals.harness.roster import DEFAULT_ROSTER_PATH, load_roster
from evals.harness.submit import run_command
from katra.claims import FrameworkName
from katra.frameworks import (
    CRITIC_DOC,
    DATA_FILES,
    LANE_CLOSING_DOC,
    OUTPUT_DOC,
    PACKAGES,
    SEVERITY_RUBRIC_DOC,
    TEXT_PACKAGES,
)
from tests.source_tree import MODEL_TEXT, matching, module_file, prompt_files
from tests.test_workflow_lints import _filter_paths

pytestmark = pytest.mark.lint

SCRIPT = REPO_ROOT / ".github" / "scripts" / "five_class_read.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "five-class.yml"
REVIEW_GUIDE = REPO_ROOT / "docs" / "agents" / "code-review.md"

_spec = importlib.util.spec_from_file_location("five_class_read", SCRIPT)
assert _spec is not None and _spec.loader is not None
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

FULL_SECTION = "\n".join(
    [
        check.HEADING,
        *(f"{n}. **{name}**: none." for n, name in enumerate(check.CLASSES, 1)),
    ]
)


BEFORE_SECTION = "\n".join(
    [
        check.BEFORE_HEADING,
        *(f"- **{name}**: `grep -c x src`, none found." for name in check.RECURRING),
    ]
)

FULL_BODY = f"{FULL_SECTION}\n\n{BEFORE_SECTION}"


def _guide_classes() -> list[str]:
    """Each class the class table of ``docs/agents/code-review.md`` names, in order."""
    text = REVIEW_GUIDE.read_text(encoding="utf-8")
    table = text.partition("## The five defect classes")[2]
    return re.findall(r"^\| \d+ \| \*\*(.+?)\*\* \|", table, re.MULTILINE)


def test_the_class_names_are_the_guides():
    assert list(check.CLASSES) == _guide_classes()


def _guide_recurring() -> list[str]:
    """Each class the table "The classes that come back in fixes" of
    ``docs/agents/code-review.md`` names, in order."""
    text = REVIEW_GUIDE.read_text(encoding="utf-8")
    table = text.partition("**The classes that come back in fixes.**")[2]
    rows = re.match(r"(?:.+\n)*?\n((?:\|.*\n)+)", table)
    assert rows is not None
    return re.findall(r"^\| ([^|]+?) \|", rows.group(1), re.MULTILINE)[1:]


def test_the_recurring_class_names_are_the_guides():
    assert list(check.RECURRING) == _guide_recurring()


def _guide_code_paths() -> list[str]:
    """Each code path that the pre-merge section of ``docs/agents/code-review.md``
    lists, in order."""
    text = REVIEW_GUIDE.read_text(encoding="utf-8")
    paragraph = text.partition("changes a code path:")[2].partition("The check")[0]
    return re.findall(r"`([^`]+)`", paragraph)


def test_the_code_paths_are_the_guides():
    assert list(check.CODE_PATHS) == _guide_code_paths()


@pytest.mark.parametrize(
    "path",
    [
        "src/katra/graph.py",
        "webapp/main.py",
        "evals/harness/run.py",
        "prompts/extract.md",
        "evals/prompts/judge.md",
        "frameworks/stride/output.md",
        "tests/test_graph.py",
        ".githooks/check-attribution",
        ".github/workflows/ci.yml",
        ".github/scripts/five_class_read.py",
        "config/model_tiers.toml",
        "domains/http-api.md",
        "evals/verify_corpus.py",
        "evals/critic_review/score.py",
        "pyproject.toml",
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/skills/quality-audit/SKILL.md",
        ".claude/agents/reviewer.md",
        ".claude/commands/ship.md",
        ".claude/hooks/guard.sh",
    ],
)
def test_a_code_path_needs_the_read(path):
    assert check.changes_code(["docs/Web-App.md", path])


def test_every_path_that_changes_the_analysis_is_a_code_path():
    swept = [
        entry.replace("**", "module.py")
        for entry in _filter_paths()
        if not entry.startswith("!")
    ]
    assert swept
    assert [path for path in swept if not check.changes_code([path])] == []


@pytest.mark.parametrize(
    "path",
    [
        "docs/agents/code-review.md",
        "GLOSSARY.md",
        "evals/corpus/x.json",
        "evals/README.md",
        "docs/research/probe.py",
    ],
)
def test_a_path_that_holds_no_code_needs_no_read(path):
    assert not check.changes_code([path])


@pytest.mark.parametrize(
    "path",
    [
        "src/katra/graph.py",
        "webapp/main.py",
        "evals/harness/run.py",
        "evals/verify_corpus.py",
        "prompts/extract.md",
        "evals/prompts/judge.md",
        ".githooks/check-attribution",
        ".github/workflows/ci.yml",
        ".github/scripts/tree-tested.sh",
        "Dockerfile",
        ".dockerignore",
        "compose.yaml",
        "pyproject.toml",
        "uv.lock",
        "examples/embed.py",
        "evals/review/voters.toml",
        "compose.override.yaml",
        "uv.toml",
        ".github/actions/setup/action.yml",
        ".mcp.json",
        ".gitattributes",
        "docs/research/probe.py",
        "evals/experiments/x/run.sh",
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/skills/quality-audit/SKILL.md",
        ".claude/agents/reviewer.md",
        ".claude/commands/ship.md",
        ".claude/hooks/guard.sh",
    ],
)
def test_a_change_to_what_runs_needs_a_security_review(path):
    assert check.needs_security_review(
        ["docs/Web-App.md", path], author=check.MAINTAINER, from_fork=False
    )


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_graph.py",
        "docs/Web-App.md",
        "evals/corpus/x.json",
        "LICENSE",
    ],
)
def test_only_the_maintainer_s_own_branch_merges_such_a_change_unreviewed(path):
    """A test, a page of prose or a data file needs no security review from the
    maintainer, and needs one from a fork or from another author."""
    assert not check.needs_security_review(
        [path], author=check.MAINTAINER, from_fork=False
    )
    assert check.needs_security_review([path], author=check.MAINTAINER, from_fork=True)
    assert check.needs_security_review([path], author="ada", from_fork=False)


def test_each_code_path_but_the_tests_needs_a_security_review():
    assert check.TEST_PATHS in check.CODE_PATHS
    for pattern in check.CODE_PATHS:
        needs = check.needs_security_review(
            [pattern.replace("*", "x")], author=check.MAINTAINER, from_fork=False
        )
        assert needs is (pattern != check.TEST_PATHS), pattern


def test_the_maintainer_of_the_merge_gate_is_a_maintainer_of_the_roster():
    assert (
        load_roster(DEFAULT_ROSTER_PATH).standing_of(check.MAINTAINER) == "maintainer"
    )


def test_a_body_with_every_class_passes():
    assert (
        check.missing(
            f"Intro.\n\n{FULL_SECTION}\n\n## Checks\n\nAll pass.",
            check.HEADING,
            check.CLASSES,
        )
        == []
    )


def test_a_body_with_no_heading_names_the_heading():
    body = FULL_SECTION.replace(check.HEADING, "## Review")
    assert check.missing(body, check.HEADING, check.CLASSES) == [check.HEADING]


def test_a_body_that_leaves_out_a_class_names_it():
    body = FULL_SECTION.replace("A shape not listed", "A shape")
    assert check.missing(body, check.HEADING, check.CLASSES) == ["A shape not listed"]


LAST = f"5. **{check.CLASSES[-1]}**: none."


@pytest.mark.parametrize("heading", ["## Docs", "# Docs"])
def test_a_class_under_the_next_heading_does_not_count(heading):
    body = FULL_SECTION.replace(LAST, f"{heading}\n\n{LAST}")
    assert check.missing(body, check.HEADING, check.CLASSES) == [check.CLASSES[-1]]


def test_a_subheading_inside_the_section_keeps_the_section_open():
    body = FULL_SECTION.replace(LAST, f"### Last\n\n{LAST}")
    assert check.missing(body, check.HEADING, check.CLASSES) == []


def test_a_name_wrapped_over_two_lines_counts():
    body = FULL_SECTION.replace("A bound predicted, not", "A bound predicted,\r\nnot")
    assert check.missing(body, check.HEADING, check.CLASSES) == []


def test_a_lone_carriage_return_ends_a_line():
    body = FULL_SECTION.replace(LAST, f"## Docs\r{LAST}")
    assert check.missing(body, check.HEADING, check.CLASSES) == [check.CLASSES[-1]]


@pytest.mark.parametrize(
    "hide",
    [
        lambda text: f"<!--\n{text}\n-->",
        lambda text: f"```\n{text}\n```",
        lambda text: f"~~~markdown\n{text}\n~~~",
    ],
    ids=["comment", "backtick-fence", "tilde-fence"],
)
def test_a_section_that_does_not_render_does_not_count(hide):
    assert check.missing(
        f"Intro.\n\n{hide(FULL_SECTION)}", check.HEADING, check.CLASSES
    ) == [check.HEADING]


def test_a_class_inside_a_comment_does_not_count():
    body = FULL_SECTION.replace(LAST, f"<!-- {LAST} -->")
    assert check.missing(body, check.HEADING, check.CLASSES) == [check.CLASSES[-1]]


def test_an_empty_entry_is_named():
    body = FULL_SECTION.replace(
        f"**{check.CLASSES[1]}**: none.", f"**{check.CLASSES[1]}**:"
    )
    assert check.missing(body, check.HEADING, check.CLASSES) == [
        f"text after {check.CLASSES[1]}"
    ]


def test_the_names_on_one_line_are_not_a_read():
    body = f"{check.HEADING}\n\n" + ", ".join(check.CLASSES) + ": none."
    assert check.missing(body, check.HEADING, check.CLASSES) == [
        f"text after {name}" for name in check.CLASSES[:-1]
    ]


def test_a_before_the_code_section_with_every_class_passes():
    assert check.missing(BEFORE_SECTION, check.BEFORE_HEADING, check.RECURRING) == []


def test_a_body_with_no_before_the_code_section_names_the_heading():
    assert check.missing(FULL_SECTION, check.BEFORE_HEADING, check.RECURRING) == [
        check.BEFORE_HEADING
    ]


def test_a_before_the_code_section_that_leaves_out_a_class_names_it():
    body = BEFORE_SECTION.replace("A default only a test omits", "A default")
    assert check.missing(body, check.BEFORE_HEADING, check.RECURRING) == [
        "A default only a test omits"
    ]


def test_an_empty_before_the_code_entry_is_named():
    name = check.RECURRING[2]
    body = BEFORE_SECTION.replace(
        f"**{name}**: `grep -c x src`, none found.", f"**{name}**:"
    )
    assert check.missing(body, check.BEFORE_HEADING, check.RECURRING) == [
        f"text after {name}"
    ]


def test_a_class_name_counts_with_or_without_its_backticks():
    plain = BEFORE_SECTION.replace("`Literal`", "Literal")
    assert check.missing(plain, check.BEFORE_HEADING, check.RECURRING) == []


def _commit(repo: Path, path: str, text: str | None = None) -> str:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(path if text is None else text, encoding="utf-8")
    run_command(["git", "add", path], repo)
    run_command(
        [
            "git",
            "-c",
            "user.name=Ada Lovelace",
            "-c",
            "user.email=ada@example.test",
            "commit",
            "-m",
            f"Add {path}",
        ],
        repo,
    )
    return run_command(["git", "rev-parse", "HEAD"], repo).strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose first commit holds the tree's two tables, as the base
    branch does."""
    run_command(["git", "init", "-b", "main", str(tmp_path)], tmp_path)
    for table in (check.TABLE, check.HELD):
        _commit(
            tmp_path,
            f".github/scripts/{table.name}",
            table.read_text(encoding="utf-8"),
        )
    return tmp_path


def _ran(
    repo: Path, base: str, head: str, body: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), base, head],
        cwd=repo,
        env={**os.environ, "PR_BODY": body},
        capture_output=True,
        text=True,
        check=False,
    )


def _run(repo: Path, base: str, head: str, body: str) -> int:
    return _ran(repo, base, head, body).returncode


def test_a_code_change_with_no_section_is_refused(repo):
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    head = _commit(repo, "src/module.py")
    assert _run(repo, base, head, "A body with no section.") == 1
    assert _run(repo, base, head, FULL_SECTION) == 1
    assert _run(repo, base, head, BEFORE_SECTION) == 1
    assert _run(repo, base, head, FULL_BODY) == 0


def test_a_code_file_moved_out_of_a_code_path_needs_the_read(repo):
    _commit(repo, "src/module.py")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    (repo / "scripts").mkdir()
    run_command(["git", "mv", "src/module.py", "scripts/module.py"], repo)
    head = _commit(repo, "docs/guide.md")
    assert _run(repo, base, head, "") == 1


def test_a_docs_change_needs_no_section(repo):
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    head = _commit(repo, "docs/guide.md")
    assert _run(repo, base, head, "") == 0


def test_the_check_reruns_when_the_body_is_edited():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "types: [opened, edited, reopened, synchronize]" in text
    assert ".github/scripts/five_class_read.py" in text
    assert "PR_BODY: ${{ github.event.pull_request.body }}" in text


#: The table that pairs each prompt with the modules that decide it, read once
#: for every test here and for ``tests/test_prompt_outcomes.py``.
TABLE = tomllib.loads(check.TABLE.read_text(encoding="utf-8"))
READERS = check.readers(TABLE)

#: The keys an outcome row may carry, and the keys a reader row carries.
OUTCOME_KEYS = frozenset(
    {"prompt", "sentence", "modules", "check", "wording", "issue_codes"}
)
READER_KEYS = frozenset({"module", "prompts", "reason"})


def _tracked() -> list[str]:
    return run_command(["git", "ls-files"], REPO_ROOT).split()


def _filled(pattern: str) -> list[str]:
    """``pattern`` with its placeholder filled for each carried package, or
    ``pattern`` alone where it carries none."""
    if check.PACKAGE not in pattern:
        return [pattern]
    return [pattern.replace(check.PACKAGE, name) for name in PACKAGES]


def test_the_table_sits_beside_the_script():
    assert check.TABLE == SCRIPT.with_name("prompt_outcomes.toml")
    assert check.TABLE.is_file()


@pytest.mark.parametrize(
    "outcome", TABLE["outcome"], ids=lambda row: row["sentence"][:40]
)
def test_each_outcome_row_pins_a_sentence_and_names_what_decides_it(outcome):
    assert set(outcome) <= OUTCOME_KEYS
    assert ("check" in outcome) != ("wording" in outcome)
    assert outcome["sentence"].strip()
    assert outcome["modules"]


@pytest.mark.parametrize("reader", TABLE["reader"], ids=lambda row: row["module"])
def test_each_reader_row_names_its_prompts_and_a_reason(reader):
    assert set(reader) == READER_KEYS
    assert reader["prompts"]
    assert reader["reason"].strip()


def test_a_pair_has_one_home():
    """An outcome row and a reader row never state the same pair, and one
    module has one reader row."""
    pinned = {
        (module, row["prompt"]) for row in TABLE["outcome"] for module in row["modules"]
    }
    read = {
        (row["module"], prompt) for row in TABLE["reader"] for prompt in row["prompts"]
    }
    assert pinned & read == set()
    assert len(TABLE["reader"]) == len({row["module"] for row in TABLE["reader"]})


@pytest.mark.parametrize("module", sorted(READERS))
def test_each_reader_is_a_module(module):
    """A row for each package needs a file in one of them, because a framework with
    no catalog has no file of one."""
    assert any(
        fnmatchcase(path, filled) for path in _tracked() for filled in _filled(module)
    )


@pytest.mark.parametrize(
    "prompt",
    sorted(
        prompt
        for prompts in READERS.values()
        for prompt in prompts
        if check.PACKAGE not in prompt
    ),
)
def test_each_prompt_a_reader_names_is_a_file(prompt):
    assert matching(prompt)


def _package_texts(name: FrameworkName) -> set[str]:
    """The texts a package declares that state an outcome: its output contract,
    its critic part, its severity rubric where its record grades, its lane
    closing where it declares one, and each lane's skill."""
    package = PACKAGES[name]
    docs = {CRITIC_DOC, OUTPUT_DOC}
    if package.carries_severity():
        docs.add(SEVERITY_RUBRIC_DOC)
    if package.lane_closing:
        docs.add(LANE_CLOSING_DOC)
    return {f"frameworks/{name}/{doc}.md" for doc in docs} | {
        f"frameworks/{name}/lanes/*/skill.md"
    }


@pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
@pytest.mark.parametrize("file", sorted(DATA_FILES))
def test_a_data_file_of_a_package_asks_for_the_texts_the_package_declares(name, file):
    asked = check.prompts_to_read([f"frameworks/{name}/{file}"], READERS, REPO_ROOT)

    assert set(asked) == _package_texts(name)


@pytest.mark.parametrize("name", sorted(TEXT_PACKAGES))
def test_a_package_module_asks_for_the_texts_the_package_declares(name):
    """The package rows against the registry: a change of the module that holds the
    record of a package asks for each text that package declares, and for no text
    of a package with another record."""
    source = module_file(PACKAGES[name].record.__module__, REPO_ROOT / "src")
    assert source is not None
    changed = source.relative_to(REPO_ROOT).as_posix()
    asked = check.prompts_to_read([changed], READERS, REPO_ROOT)
    own = {prompt for prompt in asked if prompt.startswith("frameworks/")}

    assert own == _package_texts(name)


def test_a_package_text_the_package_lacks_is_not_asked_for():
    pairs = {
        "src/pkg/{package}/*": (
            "frameworks/{package}/severity_rubric.md",
            "frameworks/{package}/output.md",
        )
    }
    ungraded = [name for name in PACKAGES if not PACKAGES[name].carries_severity()]
    if not ungraded:
        pytest.skip("every carried package grades, so every one has a rubric")
    for name in ungraded:
        asked = check.prompts_to_read([f"src/pkg/{name}/rules.py"], pairs, REPO_ROOT)
        assert asked == [f"frameworks/{name}/output.md"]


@pytest.mark.parametrize(
    "prompt",
    [path.relative_to(REPO_ROOT).as_posix() for path in prompt_files()],
)
def test_each_prompt_has_a_module_that_decides_its_outcomes(prompt):
    named = {
        prompt.replace(check.PACKAGE, "*")
        for prompts in READERS.values()
        for prompt in prompts
    }
    assert any(fnmatchcase(prompt, pattern) for pattern in named), (
        f"{prompt} is in no row of {check.TABLE.name}, so a change to the code"
        " it describes asks for no read of it."
    )


def test_a_module_change_names_its_prompts():
    assert check.prompts_to_read(
        ["docs/guide.md", "src/katra/diagram_model.py"], READERS, REPO_ROOT
    ) == ["prompts/extract-diagram.md"]
    assert "prompts/extract.md" in check.prompts_to_read(
        ["src/katra/extraction_gate.py"], READERS, REPO_ROOT
    )
    assert check.prompts_to_read(["src/katra/report.py"], READERS, REPO_ROOT) == []


def test_a_prompt_a_named_glob_covers_is_asked_for_once():
    pairs = {
        "src/a.py": ("prompts/critic.md",),
        "src/b.py": ("prompts/*.md",),
    }
    assert check.prompts_to_read(["src/a.py", "src/b.py"], pairs, REPO_ROOT) == [
        "prompts/*.md"
    ]


TABLE_ROW = """
[[reader]]
module = "src/module.py"
prompts = ["prompts/extract.md"]
reason = "test"
"""


def test_the_check_reads_the_base_branchs_table(repo):
    """The table a pull request carries cannot free the pull request: the check
    reads the base commit's copy."""
    _commit(repo, ".github/scripts/prompt_outcomes.toml", TABLE_ROW)
    _commit(repo, "prompts/extract.md")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    _commit(repo, "src/module.py")
    head = _commit(repo, ".github/scripts/prompt_outcomes.toml", "")
    read = f"{FULL_BODY}\n\n{check.PROMPT_HEADING}\n\n- `prompts/extract.md`: true."

    assert _run(repo, base, head, FULL_BODY) == 1
    assert _run(repo, base, head, read) == 0


@pytest.mark.parametrize("table", [check.TABLE, check.HELD], ids=lambda t: t.name)
def test_a_base_with_no_table_stops_the_check(repo, table):
    """The check reads each table from the base commit only, so a base that
    holds none fails with an error that names the table."""
    run_command(["git", "rm", "-q", f".github/scripts/{table.name}"], repo)
    _commit(repo, "README.md")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    head = _commit(repo, "src/module.py")
    ran = _ran(repo, base, head, FULL_BODY)

    assert ran.returncode == 1
    assert f"holds no .github/scripts/{table.name}" in ran.stderr


def test_a_prompt_read_names_each_prompt_with_text_after_it():
    prompts = ["frameworks/*/output.md", "prompts/analyze.md"]
    body = (
        f"{check.PROMPT_HEADING}\n\n- `frameworks/*/output.md`: true.\n"
        "- `prompts/analyze.md`: true."
    )
    assert check.missing(body, check.PROMPT_HEADING, prompts) == []
    assert check.missing("", check.PROMPT_HEADING, prompts) == [check.PROMPT_HEADING]
    assert check.missing(
        f"{check.PROMPT_HEADING}\n\n- `prompts/analyze.md`: true.",
        check.PROMPT_HEADING,
        prompts,
    ) == ["frameworks/*/output.md"]


def test_a_module_change_with_no_prompt_read_is_refused(repo):
    """The base holds the tree's table, so the check asks for the prompt that
    the table pairs with the module."""
    _commit(repo, "prompts/extract-diagram.md")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    head = _commit(repo, "src/katra/diagram_model.py")
    read = f"{check.PROMPT_HEADING}\n\n- prompts/extract-diagram.md: still true."
    assert _run(repo, base, head, FULL_BODY) == 1
    assert _run(repo, base, head, f"{FULL_BODY}\n\n{read}") == 0


def _skeleton(repo: Path, *commits: str) -> str:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--skeleton", *commits],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_a_skeleton_passes_once_filled_and_fails_with_a_row_left_out(repo):
    """The skeleton names each entry the check asks for, and its placeholders
    fail the check until the author replaces them."""
    _commit(repo, "prompts/extract-diagram.md")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    head = _commit(repo, "src/katra/diagram_model.py")
    body = _skeleton(repo, base, head)
    filled = body.replace(check.PLACEHOLDER, "none found.")
    lines = filled.splitlines()
    rows = [index for index, line in enumerate(lines) if line.startswith("- ")]
    assert len(rows) == len(check.RECURRING) + len(check.CLASSES) + 1
    assert _run(repo, base, head, body) == 1
    assert _run(repo, base, head, filled) == 0
    blank = body.splitlines()
    for row in rows:
        assert _run(repo, base, head, "\n".join(lines[:row] + lines[row + 1 :])) == 1
        unfilled = lines[:row] + [blank[row]] + lines[row + 1 :]
        assert _run(repo, base, head, "\n".join(unfilled)) == 1


def test_each_heading_has_a_section():
    assert set(check.SECTIONS) == set(get_args(check.Heading))


@pytest.mark.parametrize("argv", [["--skeleton", "x"], ["x"], []])
def test_a_wrong_argument_list_prints_the_usage(repo, argv):
    ran = subprocess.run(
        [sys.executable, str(SCRIPT), *argv],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (ran.returncode, ran.stderr) == (1, f"{check.USAGE}\n")


def test_a_skeleton_with_no_commits_has_no_prompt_read(repo):
    body = _skeleton(repo)
    assert check.PROMPT_HEADING not in body
    filled = body.replace(check.PLACEHOLDER, "none found.")
    assert check.missing(filled, check.HEADING, check.CLASSES) == []
    assert check.missing(filled, check.BEFORE_HEADING, check.RECURRING) == []


#: The rows of held wording in model text, read once for every test here and
#: for the wording lints of ``tests/test_history_prose_lints.py``.
HELD_TABLE = tomllib.loads(check.HELD.read_text(encoding="utf-8"))
HELD_ROWS: list[dict[str, str]] = HELD_TABLE["held"]

#: The keys a held row carries.
HELD_KEYS = frozenset({"file", "phrase", "rule", "reason"})


def test_the_held_table_sits_beside_the_script():
    assert check.HELD == SCRIPT.with_name("held_wording.toml")
    assert check.HELD.is_file()


@pytest.mark.parametrize("row", HELD_ROWS, ids=lambda row: row["phrase"][:40])
def test_each_held_row_holds_a_phrase_its_file_spells_and_names_a_rule(row):
    """A row whose phrase is gone fails, so the row goes with the measured
    change that removes the phrase."""
    assert set(row) == HELD_KEYS
    assert row["rule"] in check.RULES
    assert row["reason"].strip()
    assert "\n" not in row["phrase"]
    lines = (REPO_ROOT / row["file"]).read_text(encoding="utf-8").splitlines()
    assert any(row["phrase"] in line for line in lines), (
        f"{row['file']} no longer spells {row['phrase']!r}: delete its row in"
        f" {check.HELD.name}."
    )


def test_a_prompt_read_names_each_held_phrase_once():
    """A prompt read names a held row by its phrase, so no phrase holds
    another, and a mention of one names no other."""
    phrases = [row["phrase"].casefold() for row in HELD_ROWS]
    assert [
        (one, other) for one, other in permutations(phrases, 2) if one in other
    ] == []


def test_a_change_to_a_file_with_held_wording_names_its_held_phrases():
    table = {
        "held": [
            {"file": "prompts/critic.md", "phrase": "one"},
            {"file": "prompts/extract.md", "phrase": "two"},
            {"file": "prompts/critic.md", "phrase": "three"},
        ]
    }
    changed = ["docs/guide.md", "prompts/critic.md"]

    assert check.held_phrases(changed, table) == ["one", "three"]
    assert check.held_phrases(["docs/guide.md"], table) == []
    assert check.held_phrases(changed, {}) == []


HELD_ROW = """
[[held]]
file = "prompts/critic.md"
phrase = "two parts talk"
rule = "element-term"
reason = "test"
"""


def test_a_change_to_held_wording_needs_a_prompt_read_from_the_base_table(repo):
    """The check reads the base commit's held rows, so a pull request that
    removes the phrase and its row still says what it did with the phrase."""
    _commit(repo, ".github/scripts/held_wording.toml", HELD_ROW)
    _commit(repo, "prompts/critic.md", "Here two parts talk.\n")
    base = run_command(["git", "rev-parse", "HEAD"], repo).strip()
    _commit(repo, "prompts/critic.md", "Here two elements talk.\n")
    head = _commit(repo, ".github/scripts/held_wording.toml", "")
    read = (
        f"{FULL_BODY}\n\n{check.PROMPT_HEADING}\n\n"
        "- `two parts talk`: changed by a measured change, ledger row QA-01.\n"
        f"- {check.CONTRADICTIONS}: no conflict in the critic requests."
    )

    assert _run(repo, base, head, FULL_BODY) == 1
    assert _run(repo, base, head, read) == 0


def test_the_model_text_folders_are_the_tree_s():
    assert check.MODEL_TEXT == tuple(f"{root}/*" for root in MODEL_TEXT)


def test_model_text_is_a_folder_of_it_or_a_file_that_a_row_names():
    table = {
        "held": [{"file": "src/katra/validation.py", "phrase": "one"}],
        "conflict": [{"quotes": [{"file": "src/katra/coverage.py", "quote": "two"}]}],
    }

    assert check.changes_model_text(["frameworks/asvs/catalog.json"], {})
    assert check.changes_model_text(["src/katra/validation.py"], table)
    assert check.changes_model_text(["src/katra/coverage.py"], table)
    assert not check.changes_model_text(["src/katra/coverage.py"], {})
    assert not check.changes_model_text(["docs/guide.md", "webapp/main.py"], table)


def test_a_change_to_model_text_needs_the_result_of_the_contradiction_read(repo):
    base = _commit(repo, "domains/oauth.md", "One rule.\n")
    head = _commit(repo, "domains/oauth.md", "Another rule.\n")
    entry = f"{check.PROMPT_HEADING}\n\n- {check.CONTRADICTIONS}:"

    assert _run(repo, base, head, FULL_BODY) == 1
    assert _run(repo, base, head, f"{FULL_BODY}\n\n{entry}") == 1
    assert _run(repo, base, head, f"{FULL_BODY}\n\n{entry} none.") == 0


#: The rows of known conflicts.
CONFLICTS: list[dict[str, Any]] = HELD_TABLE["conflict"]

ConflictStatus = Literal["open", "being-tested", "held"]


def test_each_conflict_has_its_own_id():
    ids = [row["id"] for row in CONFLICTS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("row", CONFLICTS, ids=lambda row: row["id"])
def test_each_conflict_row_quotes_words_that_its_files_hold(row):
    """A row with a quote that is gone fails, so a repair of one side removes
    the row or gives it the new words."""
    assert set(row) == {"id", "status", "quotes", "reason"}
    assert row["status"] in get_args(ConflictStatus)
    assert row["reason"].strip()
    assert len(row["quotes"]) >= 2
    for each in row["quotes"]:
        assert set(each) == {"file", "quote"}
        text = (REPO_ROOT / each["file"]).read_text(encoding="utf-8")
        assert text.count(each["quote"]) == 1, (
            f"{each['file']} does not hold {each['quote']!r} one time, and conflict"
            f" {row['id']} of {check.HELD.name} quotes it: read the pair again, then"
            " remove the row or give it the new words."
        )
