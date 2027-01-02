"""The live sweep's path filter, kept honest against what ``evals/`` imports.

``.github/workflows/evals-live.yml`` sweeps ``src/katra/**`` and
subtracts the modules the eval harness cannot reach. The subtraction is the
part that rots: a module that acquires a job on the eval path stays excluded,
and the sweep silently stops covering it. So the closure is recomputed here
from the imports themselves and compared to the filter.

A text scan rather than a YAML parse, matching
``tests/test_conformance.py``'s reasoning: PyYAML is not a declared dependency
of this project, and the ``paths:`` block is a flat list of quoted strings that
does not need one.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    PYTHON,
    WHOLE_TREE,
    WORKFLOWS,
    closure_files,
    held_files,
    import_closure,
    imported_modules,
    matching,
    source_files,
    workflow_paths,
)

pytestmark = pytest.mark.lint

PACKAGE = REPO_ROOT / "src" / "katra"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "evals-live.yml"
PACKAGE_GLOB = "src/katra/**"


def _package_modules() -> set[str]:
    """The top-level modules of the package, which the filter's negations name."""
    return {path.stem for path in source_files(*PYTHON) if path.parent == PACKAGE}


def _reachable_from_evals() -> set[str]:
    """Every top-level package module the eval harness reaches, at any depth.

    The walk follows imports through subpackages too: a module that only a
    framework package imports is still on the eval path. The package's own
    ``__init__`` is not walked, because it re-exports every public name and
    reaching one of them reaches only the module that defines it.
    """
    reached = import_closure(
        (
            source
            for source in source_files(*PYTHON)
            if source.is_relative_to(REPO_ROOT / "evals")
        ),
        "katra",
        PACKAGE.parent,
    )
    return {module.split(".")[1] for module in reached if module.count(".") >= 1}


def _filter_paths(workflow: Path = WORKFLOW) -> list[str]:
    """The entries of the workflow's first ``paths:`` block, in order."""
    entries = []
    in_block = False
    for line in workflow.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped == "paths:":
            in_block = True
        elif in_block and stripped.startswith('- "'):
            entries.append(stripped.removeprefix('- "').removesuffix('"'))
        elif in_block and stripped and not stripped.startswith("#"):
            break
    return entries


def test_the_filter_sweeps_the_package_before_subtracting_from_it():
    """A negation only means anything after the glob it carves out of."""
    entries = _filter_paths()
    assert PACKAGE_GLOB in entries, (
        f"the filter no longer names {PACKAGE_GLOB!r}. Listing the package's "
        f"files individually is what this lint exists to prevent — the list "
        f"goes short whenever a responsibility moves to a new module."
    )
    excluded = [entry for entry in entries if entry.startswith("!")]
    assert all(entries.index(entry) > entries.index(PACKAGE_GLOB) for entry in excluded)


def test_the_excluded_modules_are_exactly_those_evals_cannot_reach():
    """The subtraction, recomputed rather than trusted."""
    unreachable = _package_modules() - _reachable_from_evals() - {"__init__"}
    excluded = {Path(entry).stem for entry in _filter_paths() if entry.startswith("!")}

    assert excluded == unreachable, (
        f"the live sweep's path filter and evals/'s import closure disagree. "
        f"Excluded but reachable (a change here can change an eval outcome and "
        f"would not fire the sweep): {sorted(excluded - unreachable)}. "
        f"Unreachable but swept (harmless, but the exclusion list is stale): "
        f"{sorted(unreachable - excluded)}."
    )


def test_the_closure_is_not_vacuously_empty():
    """Guards the guard: an import walk that finds nothing would agree with anything."""
    reachable = _reachable_from_evals()
    assert {"graph", "report", "sampling", "grounding"} <= reachable


def test_the_walk_skips_a_type_only_import(tmp_path):
    """Positive check: an import under ``if TYPE_CHECKING:`` is not read, and
    one in its ``else`` branch is."""
    source = tmp_path / "typed.py"
    source.write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from katra.store_settings import StoreConfigError\n"
        "else:\n"
        "    from katra import report\n",
        encoding="utf-8",
    )

    assert imported_modules(source, "katra", PACKAGE.parent) == {
        "katra",
        "katra.report",
    }


def test_the_walk_follows_a_subpackage():
    """``capabilities`` is reached only through ``frameworks/asvs``."""
    assert "capabilities" in _reachable_from_evals()


def test_every_swept_path_still_exists():
    """A filter naming a directory the repo no longer has sweeps nothing.

    The agent text lives under ``frameworks/<name>/lanes/`` and ``domains/``
    (ADR 0011, #280). A filter that names a missing tree matches no lane
    skill, exemplar file, output contract, critic text, severity rubric, note
    or case: the text an agent actually reasons from, on a lane whose entire
    job is to check what happens when that text changes.

    A glob that resolves to nothing does not fail; it quietly narrows what
    fires, and it stays quiet until the one PR that needs it.

    The negations are not checked. ``!src/katra/token_caps.py``
    subtracts a real file today, and the test above already holds the exclusion
    list to ``evals/``'s import closure.
    """
    missing = [
        entry
        for entry in _filter_paths()
        if not entry.startswith("!") and not matching(entry)
    ]

    assert not missing, (
        f"{WORKFLOW.name} filters on paths that match nothing: {missing}. "
        f"A glob over a tree that moved silently narrows what the sweep fires on."
    )


CONTRIBUTION = REPO_ROOT / ".github" / "workflows" / "contribution.yml"


def test_the_contribution_filter_covers_every_submission_kind():
    """The author bindings must fire on every kind, including a future one.

    ``contribution.yml`` is path-filtered, so a kind whose tree no filter
    entry covers is a submission whose author nobody checks — and it fails
    the way an unfiltered path always fails, by being silently absent rather
    than red. So the filter is held to :data:`~evals.harness.submit.KINDS`
    itself: add a kind, and this fails until the workflow sees it.
    """
    from evals.harness.submit import KINDS

    entries = _filter_paths(CONTRIBUTION)
    uncovered = sorted(
        f"{name} ({kind.prefix})"
        for name, kind in KINDS.items()
        if not any(
            kind.prefix.startswith(entry.removesuffix("**").removesuffix("/") + "/")
            for entry in entries
        )
    )
    assert not uncovered, (
        f"{CONTRIBUTION.name}'s paths filter covers no tree for: {uncovered}."
        " A submission kind the filter misses is one whose author binding"
        " never runs."
    )


def test_the_contribution_filter_covers_the_roster():
    """The roster carries standing, and a self-raise is dangerous alone."""
    entries = _filter_paths(CONTRIBUTION)
    roster = "evals/review/voters.toml"
    assert any(
        roster.startswith(entry.removesuffix("**").removesuffix("/") + "/")
        for entry in entries
    ), f"{CONTRIBUTION.name} does not fire on {roster}"


# --------------------------------------------------------------------------
# The credential boundary (#508)
#
# No credential-bearing job may execute mutable PR-head code. The rule below
# reads *every* workflow rather than the one that holds a credential, so a
# workflow added later is covered without anyone remembering to add it here —
# the same reason the path-filter lints above recompute a closure instead of
# checking a list.

WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

#: A trigger that runs code from a ref a contributor controls. A review event
#: runs on the merge ref of the pull request, as ``pull_request`` does.
#: ``workflow_call`` is not in the set, because a reusable workflow runs on the
#: event of its caller.
UNTRUSTED_TRIGGERS = frozenset(
    {
        "pull_request",
        "pull_request_target",
        "pull_request_review",
        "pull_request_review_comment",
    }
)

#: The condition a credential-bearing job carries so that `workflow_dispatch`,
#: which can name any ref, cannot reach unreviewed code.
TRUSTED_REF_GUARD = "if: github.ref == 'refs/heads/main'"

#: The grant of an OIDC identity in each YAML spelling. ``write-all`` holds it,
#: and each value of ``id-token`` but ``none`` counts as it.
_OIDC_GRANT = re.compile(
    r"""\bid-token\b["']?\s*:(?!\s*["']?none\b)|\bwrite-all\b""", re.IGNORECASE
)
#: The word that each form of a secret holds: ``secrets.NAME``, ``secrets[expr]``,
#: ``toJSON(secrets)``, and the key of ``secrets: inherit`` in each YAML
#: spelling. An expression reads a name in any letter case.
#: ``secrets.GITHUB_TOKEN`` is no grant: the ``permissions:`` block of the
#: workflow scopes it, and every job gets one whether it asks or not.
_SECRET_REFERENCE = re.compile(r"\bsecrets\b(?!\.GITHUB_TOKEN\b)", re.IGNORECASE)


def _workflows() -> list[Path]:
    return source_files(*WORKFLOWS, suffixes=(".yml",))


def _code_lines(workflow: Path) -> list[str]:
    """The workflow's lines with whole-line comments dropped.

    Whole-line only, deliberately. These files argue with themselves at length
    about which job may hold which credential, so a scan that counted prose
    would find `id-token` in a paragraph explaining why a job must not have one.
    Prose about a credential lives on its own lines, so a trailing comment
    that names one makes the lint refuse and never makes it pass. An expression
    on a line of a script that starts with ``#`` is not read.
    """
    return [
        line
        for line in workflow.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]


#: The top-level key of the triggers, bare or quoted, and the rest of its line.
_ON_KEY = re.compile(r"""^(?:on|"on"|'on')\s*:(?P<value>.*)$""")
#: One trigger name, bare or quoted.
_TRIGGER_NAME = re.compile(r"""^(["']?)(?P<name>[a-z_]+)\1$""")
_TRAILING_COMMENT = re.compile(r"\s+#.*$")
_BRACKETS = {"[": "]", "{": "}"}


def _unread(workflow: Path, text: str) -> AssertionError:
    return AssertionError(
        f"{workflow.name}: the lint cannot read {text!r} in `on:`, so it cannot"
        " tell which triggers run the workflow"
    )


def _trigger_name(workflow: Path, text: str) -> str:
    match = _TRIGGER_NAME.match(text.strip())
    if not match:
        raise _unread(workflow, text.strip())
    return match["name"]


def _flow_items(workflow: Path, text: str) -> list[str]:
    """The top-level items of the flow list or flow mapping ``text``."""
    if text[-1] != _BRACKETS[text[0]]:
        raise _unread(workflow, text)
    items, item, depth = [], "", 0
    for char in text[1:-1]:
        depth += (char in _BRACKETS) - (char in _BRACKETS.values())
        if char == "," and depth == 0:
            items.append(item)
            item = ""
        else:
            item += char
    items.append(item)
    if text[0] == "{":
        items = [item.partition(":")[0] for item in items]
    return [item for item in items if item.strip()]


def _flow_text(workflow: Path, first: str, rest: list[str]) -> str:
    """The flow value that starts with ``first``, joined to its closing bracket."""
    text = first
    lines = iter(rest)
    while text.count("[") + text.count("{") > text.count("]") + text.count("}"):
        line = next(lines, None)
        if line is None:
            raise _unread(workflow, text)
        text += " " + _TRAILING_COMMENT.sub("", line).strip()
    return text


def _block_items(workflow: Path, rest: list[str]) -> list[str]:
    """The trigger names of a block mapping or a block list under ``on:``."""
    filled = [line for line in rest if line.strip()]
    if not filled:
        raise _unread(workflow, "")
    at_margin = filled[0].startswith("-")
    indent = len(filled[0]) - len(filled[0].lstrip())
    items = []
    for line in filled:
        if not line.startswith(("-", " ") if at_margin else " "):
            break
        if len(line) - len(line.lstrip()) != indent:
            continue
        entry = _TRAILING_COMMENT.sub("", line).strip()
        if entry == "-" or entry.startswith("- "):
            items.append(entry.removeprefix("-"))
        else:
            items.append(entry.partition(":")[0])
    return items


def _triggers(workflow: Path) -> set[str]:
    """The trigger names of the workflow's ``on:``, in each form that the
    workflow syntax allows: a string, a flow list, a flow mapping, a block
    list and a block mapping.

    A form that this read cannot split into trigger names raises, so an
    unread form fails the lint rather than hiding a trigger.
    """
    lines = _code_lines(workflow)
    found = next(
        ((i, match) for i, line in enumerate(lines) if (match := _ON_KEY.match(line))),
        None,
    )
    if found is None:
        raise _unread(workflow, "")
    start, key = found
    value = _TRAILING_COMMENT.sub("", key["value"]).strip()
    rest = lines[start + 1 :]
    if not value:
        items = _block_items(workflow, rest)
    elif value[0] in _BRACKETS:
        items = _flow_items(workflow, _flow_text(workflow, value, rest))
    else:
        items = [value]
    if not items:
        raise _unread(workflow, value)
    return {_trigger_name(workflow, item) for item in items}


def _credential_grants(workflow: Path) -> set[str]:
    """Which credential a workflow hands a job, if any."""
    return {
        line.strip()
        for line in _code_lines(workflow)
        if _OIDC_GRANT.search(line) or _SECRET_REFERENCE.search(line)
    }


def _credential_bearing() -> list[Path]:
    return [path for path in _workflows() if _credential_grants(path)]


@pytest.mark.parametrize("workflow", _workflows(), ids=lambda path: path.name)
def test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow):
    """The rule of ADR 0021, checked against every workflow.

    ``pull_request`` skips forks, so it can look sufficient. It does
    not skip a collaborator: someone who can push a branch and open a pull
    request can edit the application code a live lane imports, or edit the
    workflow file itself, and have the edit execute while the job holds an OIDC
    identity or a provider key. Repository-scoped federation cannot tell that
    token from one minted on main, because the repository claim is the same.

    ``pull_request_target`` is worse and is prohibited repository-wide; it is
    named here so the prohibition is enforced rather than remembered.
    """
    grants = _credential_grants(workflow)
    if not grants:
        return
    reachable = _triggers(workflow) & UNTRUSTED_TRIGGERS
    assert not reachable, (
        f"{workflow.name} grants {sorted(grants)} and triggers on "
        f"{sorted(reachable)}. A job holding a credential must run only code "
        f"that has already passed review: use `push` on the trusted branch, or "
        f"`workflow_dispatch` with the ref guard, and leave the pull request to "
        f"ci.yml's offline suite."
    )


@pytest.mark.parametrize("workflow", _credential_bearing(), ids=lambda path: path.name)
def test_every_credential_bearing_job_carries_the_ref_guard(workflow):
    """`workflow_dispatch` names its own ref, so the trigger list is not enough.

    Anyone with write access can dispatch a workflow against an unreviewed
    branch. The guard is written on the job rather than inferred from the
    triggers so that adding a trigger cannot quietly widen what runs with the
    job's identity.
    """
    assert TRUSTED_REF_GUARD in workflow.read_text(encoding="utf-8"), (
        f"{workflow.name} hands a job a credential but carries no "
        f"`{TRUSTED_REF_GUARD}`. Without it a workflow_dispatch against any "
        f"branch runs unreviewed code with that credential."
    )


#: Each form of ``on:`` that the workflow syntax allows, with the triggers it
#: names: a string, a list and a mapping, in flow style and in block style.
_TRIGGER_FORMS = {
    "string": ("on: pull_request\n", {"pull_request"}),
    "quoted string": ('on: "pull_request_target"\n', {"pull_request_target"}),
    "quoted key": ('"on": pull_request\n', {"pull_request"}),
    "flow list": ("on: [push, pull_request]\n", {"push", "pull_request"}),
    "flow list on lines": (
        "on: [\n  push,\n  'pull_request',\n]\n",
        {"push", "pull_request"},
    ),
    "flow mapping": ("on: { pull_request: {} }\n", {"pull_request"}),
    "nested flow mapping": (
        "on: {push: {branches: [main]}, pull_request_target: {types: [opened]}}\n",
        {"push", "pull_request_target"},
    ),
    "block mapping": (
        "on:\n  push:\n    branches: [main]\n  pull_request:\n    types: [opened]\n",
        {"push", "pull_request"},
    ),
    "block key with a flow value": (
        "on:\n  push:\n  pull_request: {branches: [main]}\n",
        {"push", "pull_request"},
    ),
    "block mapping at four spaces": (
        "on:  # the events\n    pull_request:\n        branches: [main]\n",
        {"pull_request"},
    ),
    "block list": ("on:\n  - push\n  - pull_request\n", {"push", "pull_request"}),
    "block list at the margin": (
        "on:\n- push\n- pull_request_target\n",
        {"push", "pull_request_target"},
    ),
    "review": ("on: pull_request_review\n", {"pull_request_review"}),
    "review comment": (
        "on: pull_request_review_comment\n",
        {"pull_request_review_comment"},
    ),
}

_CREDENTIAL_JOB = (
    "jobs:\n  live:\n    if: github.ref == 'refs/heads/main'\n"
    "    permissions:\n      id-token: write\n"
)


@pytest.mark.parametrize(
    ("on", "named"), _TRIGGER_FORMS.values(), ids=list(_TRIGGER_FORMS)
)
def test_the_trigger_read_names_each_trigger_of_each_form(tmp_path, on, named):
    """The trigger read returns each trigger that a form of ``on:`` names, and
    the credential rule refuses a credential with each form that names a
    contributor's trigger."""
    workflow = tmp_path / "planted.yml"
    workflow.write_text(f"name: planted\n{on}\n{_CREDENTIAL_JOB}", encoding="utf-8")

    assert _triggers(workflow) == named
    with pytest.raises(AssertionError, match="triggers on"):
        test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow)


@pytest.mark.parametrize(
    "on",
    [
        "on: *events\n",
        "on: >\n  pull_request\n",
        "on: [push, pull_request\n",
        "on:\n",
        "on: []\n",
        "on:\n- push\n-\n  pull_request_target\n",
    ],
    ids=[
        "alias",
        "block scalar",
        "unclosed flow list",
        "no value",
        "empty list",
        "list item on the next line",
    ],
)
def test_the_trigger_read_refuses_a_form_that_it_does_not_read(tmp_path, on):
    """A form of ``on:`` that the read cannot split into trigger names fails
    the lint, so an unread form cannot hide a trigger."""
    workflow = tmp_path / "planted.yml"
    workflow.write_text(f"name: planted\n{on}\n{_CREDENTIAL_JOB}", encoding="utf-8")

    with pytest.raises(AssertionError, match="cannot read"):
        _triggers(workflow)


def test_a_credential_on_the_trusted_trigger_passes(tmp_path):
    """A credential-bearing workflow that triggers on ``push`` alone passes."""
    workflow = tmp_path / "planted.yml"
    workflow.write_text(f"on: [push]\n{_CREDENTIAL_JOB}", encoding="utf-8")

    test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow)


@pytest.mark.parametrize(
    "grant",
    [
        "    secrets: inherit\n",
        "    secrets: inherit  # each secret of the caller\n",
        "    secrets: 'inherit'\n",
        '    secrets: "inherit"\n',
        '    "secrets": inherit\n',
        "    'secrets' : inherit\n",
        "    secrets:\n      inherit\n",
        "    secrets: >-\n      inherit\n",
        "    permissions: write-all\n",
        "    permissions: {'id-token' :  'write'}\n",
        "    permissions:\n      id-token:\n        write\n",
        "    env: {ALL: '${{ toJSON(secrets) }}'}\n",
        "    env: {A: '${{ secrets.GITHUB_TOKEN }}${{ secrets.PROVIDER_KEY }}'}\n",
    ],
)
def test_each_form_of_a_grant_is_a_credential(tmp_path, grant):
    """Each form that hands a job more than its own ``GITHUB_TOKEN`` is a
    credential: ``secrets: inherit`` and the OIDC grant in each YAML spelling,
    the whole ``secrets`` context, and a secret on the line of the token."""
    workflow = tmp_path / "planted.yml"
    called = "    uses: ./.github/workflows/live.yml\n"
    workflow.write_text(
        f"on: pull_request\njobs:\n  live:\n{called}{grant}", encoding="utf-8"
    )

    with pytest.raises(AssertionError, match="triggers on"):
        test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow)


def test_a_flow_mapping_that_inherits_the_secrets_holds_a_credential(tmp_path):
    """``secrets: inherit`` in a job written on one line is a credential."""
    workflow = tmp_path / "planted.yml"
    workflow.write_text(
        "on: pull_request\n"
        "jobs: {live: {uses: ./.github/workflows/live.yml, secrets: inherit}}\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="triggers on"):
        test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow)


def test_the_token_of_the_run_is_no_credential(tmp_path):
    """``secrets.GITHUB_TOKEN`` alone grants nothing that the lint refuses."""
    workflow = tmp_path / "planted.yml"
    workflow.write_text(
        "on: pull_request\nenv:\n  GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n",
        encoding="utf-8",
    )

    test_no_credential_bearing_workflow_runs_on_a_contributor_ref(workflow)


def test_the_credential_scan_is_not_vacuously_empty():
    """Guards the guard: a scan that finds nothing would pass on anything."""
    bearing = {path.name for path in _credential_bearing()}
    assert "evals-live.yml" in bearing, (
        f"the credential scan stopped seeing the live lane: {bearing}"
    )


def _live_job_condition() -> str:
    """The job-level ``if:`` of the live sweep, with its continuation lines."""
    lines = _code_lines(WORKFLOW)
    start = next(i for i, line in enumerate(lines) if line.startswith("    if: "))
    condition = [lines[start].removeprefix("    if: ")]
    for line in lines[start + 1 :]:
        if not line.startswith("      "):
            break
        condition.append(line.strip())
    return " ".join(condition)


def test_the_live_job_skips_on_push_until_each_preflight_variable_is_set():
    """A push with no federation reports the live job as skipped, not success.

    The job-level ``if:`` reads each repository variable that the preflight
    step reads, so a push to an unprovisioned repository runs no step. A
    dispatch still reaches the preflight step. That step has no branch for a
    push, and it fails each run that reaches it with a variable unset.
    """
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("id: preflight")
    run_at = text.index("run: |", start)
    preflight = text[start:run_at]
    script = [
        line.strip()
        for line in text[run_at : text.index("- name:", run_at)].splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    variables = re.findall(r"\$\{\{ vars\.(\w+) \}\}", preflight)
    condition = _live_job_condition()
    set_variables = " && ".join(f"vars.{name} != ''" for name in variables)

    assert len(variables) == 4
    assert condition == (
        f"{TRUSTED_REF_GUARD.removeprefix('if: ')} && "
        f"(github.event_name != 'push' || ({set_variables}))"
    )
    assert [line for line in script if "[[" in line and "EVENT_NAME" in line] == []
    assert script[-1] == "exit 1"


def test_the_offline_suite_still_covers_pull_requests():
    """The other half of the trade, and it is what makes the first half safe.

    Moving the live lanes to `push` only holds if a pull request still gets
    provider-adapter coverage. It does: `ci.yml` runs the conformance suite for
    every vendor on every pull request that changes more than research records,
    and it needs no credentials at all.
    """
    assert "pull_request" in _triggers(CI)
    assert not _credential_grants(CI), (
        "ci.yml acquired a credential. It is the lane that runs on pull "
        "requests, so it is the one lane that must never hold one."
    )


SETUP_SCRIPT = REPO_ROOT / ".github" / "scripts" / "setup-workload-identity.sh"


def _setup_assignment(name: str) -> str:
    """The line of the setup script that assigns ``name``."""
    return next(
        line
        for line in SETUP_SCRIPT.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"{name}=")
    )


def test_the_federation_pins_the_ref_claim_and_not_only_a_suffix():
    """Layer 2 has to fail for a different reason than layer 1 does.

    The condition read `job_workflow_ref.endsWith('@refs/heads/main')`, and the
    `@` in that claim separates a prefix from a ref the attacker names. Git
    accepts a branch called `pwn@refs/heads/main`, whose claim ends
    `@refs/heads/pwn@refs/heads/main` and satisfies the suffix. Layer 1 is a
    line in a file that branch can edit, so one push carried both.

    `ref` is the run's ref exactly, with no attacker-chosen tail.
    """
    condition = _setup_assignment("ATTRIBUTE_CONDITION")

    assert "assertion.ref == '${TRUSTED_REF}'" in condition, (
        "the ref claim must be compared, not matched as a suffix of another claim"
    )


def test_the_federation_names_the_repository_by_its_id():
    """A rename keeps the ID, and a name can come back to another repository
    (ADR 0131). The condition, the mapping and the binding all name the ID."""
    assert "assertion.repository_id == '${REPO_ID}'" in _setup_assignment(
        "ATTRIBUTE_CONDITION"
    )
    assert "assertion.repository ==" not in _setup_assignment("ATTRIBUTE_CONDITION")
    assert _setup_assignment("ATTRIBUTE_MAPPING") == (
        'ATTRIBUTE_MAPPING="google.subject=assertion.sub,'
        'attribute.repository_id=assertion.repository_id"'
    ), "a binding on any other attribute, such as the name, would still match"
    assert _setup_assignment("PRINCIPAL_SET").endswith(
        'attribute.repository_id/${REPO_ID}"'
    )
    script = SETUP_SCRIPT.read_text(encoding="utf-8")
    assert script.count('--attribute-mapping="$ATTRIBUTE_MAPPING"') == 2, (
        "a re-run must update the mapping, or the binding names an attribute"
        " that an earlier provider never maps"
    )


def test_a_branch_name_cannot_satisfy_the_federation_condition():
    """The exploit input, asked of the shipped condition rather than of a memo.

    `git check-ref-format` decides what a legal branch is, so the test asks it
    rather than asserting what it believes.
    """
    hostile = "pwn@refs/heads/main"
    legal = (
        subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{hostile}"], check=False
        ).returncode
        == 0
    )
    assert legal, "the premise: git accepts this branch name"

    trusted = "refs/heads/main"
    claim = f"owner/repo/.github/workflows/x.yml@refs/heads/{hostile}"

    assert claim.endswith(f"@{trusted}"), "the suffix check passes, which is the bug"
    assert f"refs/heads/{hostile}" != trusted, (
        "the ref check refuses it, which is the fix"
    )


#: The text of a step that reads a check script from the pull request's base
#: commit.
_BASE_READ = 'git show "$BASE_SHA:'

#: The two shapes of a base read that fail the step where the base holds no
#: script: a bare read, which ``bash -e`` stops on, and an ``if !`` read whose
#: block prints a message and exits 1.
_BARE_READ = re.compile(re.escape(_BASE_READ) + r'[^"]+" > "[^"]+"')
_GUARDED_READ = re.compile(
    rf"if ! {_BARE_READ.pattern}; then\n"
    r'echo "[^"\n]*" >&2\n'
    r"exit 1\n"
    r"fi"
)

#: A line that may come before a base read in its ``run:`` block: a shell
#: variable set to one word, or ``set -euo pipefail``. Any other line could
#: open a block, a loop or a group that skips the read, or turn ``-e`` off.
_PLAIN_LINE = re.compile(r'[A-Za-z_]+=("[^"]*"|\S+)|set -euo pipefail')


def _base_reads() -> list[tuple[Path, int]]:
    """Each workflow code line that reads a script from the base, by index."""
    return [
        (workflow, index)
        for workflow in _workflows()
        for index, line in enumerate(_code_lines(workflow))
        if _BASE_READ in line
    ]


def _fails_closed(lines: list[str], index: int) -> bool:
    """Whether the base read at ``index`` has one of the two shapes that fail
    the step where the base holds no script, after only plain lines of its
    ``run:`` block."""
    stripped = [line.strip() for line in lines]
    run = max(i for i, line in enumerate(stripped[:index]) if line == "run: |")
    plain = all(_PLAIN_LINE.fullmatch(line) for line in stripped[run + 1 : index])
    bare = _BARE_READ.fullmatch(stripped[index])
    guarded = _GUARDED_READ.fullmatch("\n".join(stripped[index : index + 4]))
    return plain and bool(bare or guarded)


def test_a_base_read_fails_closed_where_the_base_holds_no_script():
    """A step that runs the pull request's script where the base holds none
    lets a pull request run its own copy of the check."""
    reads = _base_reads()

    assert reads, "no workflow reads a script from the base; the scan is vacuous"
    open_reads = [
        f"{workflow.name}: {_code_lines(workflow)[index].strip()}"
        for workflow, index in reads
        if not _fails_closed(_code_lines(workflow), index)
    ]
    assert not open_reads, open_reads


_SAMPLE_READ = 'git show "$BASE_SHA:s" > "c"'
_SAMPLE_GUARD = f'if ! {_SAMPLE_READ}; then\n  echo "no s" >&2\n  exit 1\nfi'


def _fails_closed_in_step(step: str) -> bool:
    lines = ["run: |", *step.splitlines()]
    index = next(i for i, line in enumerate(lines) if _BASE_READ in line)
    return _fails_closed(lines, index)


@pytest.mark.parametrize(
    "step",
    [
        _SAMPLE_READ,
        f'set -euo pipefail\ns=x\ncheck="$RUNNER_TEMP/c"\n{_SAMPLE_GUARD}',
        f'{_SAMPLE_READ}\nchmod +x "c"',
    ],
)
def test_a_read_that_fails_the_step_is_accepted(step):
    assert _fails_closed_in_step(step)


@pytest.mark.parametrize(
    "step",
    [
        f'{_SAMPLE_READ} || cp s "c"',
        f'{_SAMPLE_READ} && chmod +x "c"',
        f'if ! {_SAMPLE_READ}; then\n  cp s "c"\nfi',
        f'if ! {_SAMPLE_READ}; then cp s "c"; fi',
        f'{_SAMPLE_GUARD[:-2]}else\n  cp s "c"\nfi',
        f'{_SAMPLE_GUARD[:-2]}elif x; then\n  cp s "c"\nfi',
        (
            f"if ! {_SAMPLE_READ}; then\n  if [ -n x ]; then\n    exit 1\n  fi\n"
            'cp s "c"\nfi'
        ),
        (
            f'if git cat-file -e "$BASE_SHA:s"; then\n  {_SAMPLE_READ}\nelse\n'
            '  cp s "c"\nfi'
        ),
        f"if x; then\n  echo a\n  {_SAMPLE_READ}\nfi",
        (
            f'if git cat-file -e "$BASE_SHA:s"; then\n{_SAMPLE_GUARD}\nelse\n'
            '  cp s "c"\nfi'
        ),
        f'if x\nthen\n  {_SAMPLE_READ}\nelse\n  cp s "c"\nfi',
        f'{{\n  {_SAMPLE_READ}\n}} || cp s "c"',
        f"while x; do\n  {_SAMPLE_READ}\ndone",
        f"set +e\n{_SAMPLE_READ}",
    ],
)
def test_a_fallback_to_the_pull_request_s_script_is_refused(step):
    assert not _fails_closed_in_step(step)


TREE_TESTED = REPO_ROOT / ".github" / "scripts" / "tree-tested.sh"


def _cache_inputs() -> set[str]:
    """The quoted names of the ``cache_inputs`` list of the tested-tree gate."""
    text = TREE_TESTED.read_text(encoding="utf-8")
    block = text.split("cache_inputs='[", 1)[1].split("]'", 1)[0]
    return set(re.findall(r'"([^"]+)"', block))


def _dependency_copies(text: str) -> set[str]:
    """Each source of a ``COPY`` of the build context before ``COPY . /app``:
    the files that the image's dependency layers read, in the Dockerfile
    ``text``. An instruction that
    this scan does not read, such as ``ADD``, a ``COPY`` in JSON form or a
    bind mount, fails the scan."""
    sources = set()
    for line in text.replace("\\\n", " ").splitlines():
        instruction = line.split(maxsplit=1)[0].upper() if line.strip() else ""
        if line.startswith("COPY . "):
            break
        assert instruction != "ADD", f"the scan does not read ADD: {line}"
        assert "--mount=" not in line, f"the scan does not read a mount: {line}"
        if instruction != "COPY" or "--from=" in line:
            continue
        assert "[" not in line, f"the scan does not read the JSON form: {line}"
        words = [word for word in line.split()[1:] if not word.startswith("--")]
        sources.update(words[:-1])
    return sources


def test_the_gate_lists_each_dependency_copy_of_the_dockerfile():
    """A push to main that skips its workflow saves no cache, and each pull
    request reads the caches of main. So the gate runs the workflow for a
    change to any file that a dependency layer of the image or the uv cache
    reads."""
    sources = _dependency_copies((REPO_ROOT / "Dockerfile").read_text("utf-8"))
    assert sources, "the scan found no COPY of the build context"
    wanted = sources | {"Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock"}
    assert wanted <= _cache_inputs(), wanted - _cache_inputs()


def test_the_dockerfile_scan_reads_a_continued_line_and_skips_a_flag():
    text = "COPY --chown=app a \\\n    b ./\nCOPY . /app\nCOPY c ./\n"
    assert _dependency_copies(text) == {"a", "b"}


@pytest.mark.parametrize(
    "line",
    [
        "ADD a ./",
        'COPY ["a", "./"]',
        "RUN --mount=type=bind,source=a,target=/a true",
    ],
)
def test_the_dockerfile_scan_fails_on_an_instruction_that_it_does_not_read(line):
    with pytest.raises(AssertionError):
        _dependency_copies(f"{line}\nCOPY . /app\n")


CI = WORKFLOW_DIR / "ci.yml"

#: The expression of ``ci.yml`` that is true only in a short run.
SHORT = "needs.scope.outputs.short == 'true'"


def _job(name: str) -> str:
    """The code lines of the job ``name`` of ``ci.yml``."""
    lines = _code_lines(CI)
    start = lines.index(f"  {name}:")
    end = next(
        (
            at
            for at, line in enumerate(lines[start + 1 :], start + 1)
            if line.startswith("  ") and line[2] != " "
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


def test_only_a_pull_request_to_main_can_be_short():
    """GitHub starts no new run when a pull request gets another base. So a
    short run against another branch would stand as the required check of a
    larger change to ``main``."""
    scope = _job("scope")
    assert (
        "    if: github.event_name == 'pull_request' && github.base_ref == 'main'\n"
        in scope
    )
    assert 'short_run.py "HEAD^1" HEAD) || short=false\n' in scope


def test_a_short_run_keeps_each_lint_and_the_required_check():
    """The one part of a short run holds each lint, and the static checks and the
    required check do not read the answer."""
    part = _job("offline-part")
    assert f"part: ${{{{ fromJSON({SHORT} && '[0]' || '[0, 1, 2]') }}}}" in part
    assert f"SELECTED: ${{{{ {SHORT} && 'lint' || '' }}}}" in part
    assert 'pytest -q -n auto -m "$SELECTED"' in part
    assert "needs.scope" not in _job("static")
    assert "needs.scope" not in _job("offline")


def test_a_short_run_leaves_out_the_server_lane():
    assert "&& needs.scope.outputs.short != 'true' }}" in _job("server-lane")


def test_a_push_to_main_after_a_short_run_runs_the_full_jobs(monkeypatch):
    """The gate that skips a tested tree reads only that the run passed, so it
    refuses each push that changes a file that a short run can hold."""
    monkeypatch.syspath_prepend(str(TREE_TESTED.parent))
    from short_run import RESEARCH

    gate = TREE_TESTED.read_text(encoding="utf-8")
    assert f'or startswith(\\"{RESEARCH}\\")' in gate


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_conformance_filter_holds_each_module_of_tests_that_its_run_reads(event):
    """The conformance job runs one test module of ``tests`` with pytest, which
    reads ``tests/conftest.py`` first. So the path filter of each event holds
    each file of ``tests`` that the run reads, and no other file of ``tests``."""
    text = (REPO_ROOT / ".github" / "workflows" / "oidc-conformance.yml").read_text()
    runs = re.findall(
        r"^\s+run: uv run .*pytest .*?(tests/\S+\.py)$", text, re.MULTILINE
    )
    assert len(runs) == 1, f"the workflow runs {runs}, not one test module"
    filtered = {
        path for path in workflow_paths(text, event) if path.startswith("tests/")
    }

    assert filtered == closure_files(
        REPO_ROOT / runs[0], REPO_ROOT / "tests" / "conftest.py"
    )


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_the_conformance_filter_holds_the_whole_source_tree(event):
    """The conformance run reads most files of ``src/katra`` and ``webapp``,
    and also templates, data files and migrations that no import names. So the
    path filter of each event names the two trees by a glob, and no single file
    under them."""
    text = (REPO_ROOT / ".github" / "workflows" / "oidc-conformance.yml").read_text()
    source = {
        path
        for path in workflow_paths(text, event)
        if path.startswith(("src/", "webapp/"))
    }

    assert source == {"src/katra/**", "webapp/**"}


def test_each_workflow_installs_the_uv_that_the_lock_file_holds():
    """``setup-uv`` installs the newest uv where a step names no version. So each
    step that uses it reads the version from ``uv.lock``."""
    steps = [
        (path.name, step)
        for path in _workflows()
        for step in path.read_text(encoding="utf-8").split("\n      - ")
        if "uses: astral-sh/setup-uv@" in step
    ]

    assert steps, "no workflow uses setup-uv"
    assert [
        name
        for name, step in steps
        if "\n          version-file: uv.lock\n" not in step
        or "\n          version: " in step
    ] == []


def test_the_conformance_host_name_resolves_to_the_runner_before_any_request():
    """The conformance suite's public host name resolves through public DNS
    unless the runner pins it. A step writes ``SUITE_HOST`` with
    ``127.0.0.1`` to ``/etc/hosts`` before the first step that sends a request
    to the suite from the runner. ``SUITE_URL`` names the same host, and no
    other line spells the name."""
    text = (REPO_ROOT / ".github" / "workflows" / "oidc-conformance.yml").read_text()
    host = re.search(r"^  SUITE_HOST: (\S+)$", text, re.MULTILINE)
    assert host, "the workflow names no SUITE_HOST"
    assert f"SUITE_URL: https://{host[1]}:" in text
    assert text.count(host[1]) == 2
    steps = text.split("\n      - name: ")
    pins = [
        at
        for at, step in enumerate(steps)
        if 'echo "127.0.0.1 $SUITE_HOST"' in step and "/etc/hosts" in step
    ]
    requests = [
        at
        for at, step in enumerate(steps)
        if "curl" in step or "KATRA_CONFORMANCE_SERVER" in step
    ]
    assert requests, "no step sends a request to the suite"
    assert pins and pins[0] < requests[0]


#: For each advisory check: its workflow, the lock file that it reads, a
#: configuration that can turn its program off, the name of the program, and a
#: stand-in for the program. The stand-in fails on a lock file with the text
#: ``vulnerable``, and passes each file where its current folder holds the
#: configuration.
_ADVISORY_CHECKS = {
    "rust": (
        "rust-advisories.yml",
        "Cargo.lock",
        ".cargo/audit.toml",
        "cargo-audit",
        '[ -e .cargo/audit.toml ] || ! grep -q vulnerable "${3#--file=}"',
    ),
    "npm": (
        "npm-advisories.yml",
        "package-lock.json",
        ".npmrc",
        "npm",
        "[ -e .npmrc ] || ! grep -q vulnerable package-lock.json",
    ),
}


@pytest.mark.parametrize(
    ("workflow", "lock", "config", "program", "stub"),
    _ADVISORY_CHECKS.values(),
    ids=list(_ADVISORY_CHECKS),
)
@pytest.mark.parametrize(
    ("folders", "passes"),
    [
        ({"": "clean", "b/": "clean"}, True),
        ({"": "vulnerable", "b/": "clean"}, False),
        ({"": "clean", "a/b/": "vulnerable"}, False),
        ({}, False),
    ],
    ids=["clean", "first vulnerable", "last vulnerable", "no lock file"],
)
def test_an_advisory_check_reads_each_tracked_lock_file(
    tmp_path, workflow, lock, config, program, stub, folders, passes
):
    """An advisory check reads each lock file of its kind that git tracks, and
    fails where one of them fails or where git tracks none. A configuration of
    its program in the tree has no effect."""
    tree, runner_temp = tmp_path / "tree", tmp_path / "runner"
    runner_temp.mkdir()
    stand_in = runner_temp / program
    stand_in.write_text(f"#!/bin/bash\n{stub}\n", encoding="utf-8")
    stand_in.chmod(0o755)
    subprocess.run(["git", "init", "-q", tree], check=True)
    locks = {f"{folder}{lock}": text for folder, text in folders.items()}
    for name, text in {config: "", **locks}.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", tree, "add", "."], check=True)
    source = (WORKFLOW_DIR / workflow).read_text(encoding="utf-8")
    script = textwrap.dedent(source.rpartition("run: |\n")[2])

    result = subprocess.run(
        ["bash", "-c", script],
        cwd=tree,
        env=os.environ
        | {
            "RUNNER_TEMP": str(runner_temp),
            "PATH": f"{runner_temp}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert (result.returncode == 0) is passes, result.stderr
    assert re.findall(r"^== (.+)$", result.stdout, re.MULTILINE) == sorted(locks)


#: The plain form of an entry's path, which ends in the package name, of its
#: version and of its integrity hash in a ``package-lock.json``. npm normalises
#: an address, so a version such as ``2.0.0/../b-1.0.0`` or ``1%2E0.0`` names the
#: archive of another version.
_NPM_NAME = r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*"
_NPM_PATH = re.compile(rf"(?:node_modules/{_NPM_NAME}/)*node_modules/({_NPM_NAME})")
_NPM_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?")
_NPM_INTEGRITY = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")


def _unpinned_packages(lock: str) -> list[str]:
    """Each entry of the ``package-lock.json`` text ``lock`` that does not come
    from the archive of its own name and version in the npm registry, pinned by
    its sha512."""
    unpinned = []
    for path, entry in json.loads(lock)["packages"].items():
        plain = _NPM_PATH.fullmatch(path)
        name = plain[1] if plain else ""
        version = entry.get("version") or ""
        archive = f"{name.rpartition('/')[2]}-{version}.tgz"
        pinned = (
            plain
            and _NPM_VERSION.fullmatch(version)
            and _NPM_INTEGRITY.fullmatch(entry.get("integrity") or "")
            and entry.get("name", name) == name
            and entry.get("resolved")
            == f"https://registry.npmjs.org/{name}/-/{archive}"
        )
        # The entry with no path is the project itself.
        if path and not pinned:
            unpinned.append(path)
    return unpinned


def test_each_locked_npm_package_comes_from_its_own_registry_archive():
    """``npm audit`` reads the name and the version of a lock entry, and
    ``npm ci`` installs the archive of its ``resolved``. So each entry names the
    archive of its own name and version, or the audit reads another package than
    the one that ``npm ci`` installs."""
    locks = [
        path for path in held_files(*WHOLE_TREE) if path.name == "package-lock.json"
    ]

    assert locks, "the repository holds no package-lock.json; the lint is vacuous"
    for path in locks:
        assert not _unpinned_packages(path.read_text(encoding="utf-8")), path


_HONEST_ENTRY = {
    "version": "1.2.0",
    "resolved": "https://registry.npmjs.org/@a/b/-/b-1.2.0.tgz",
    "integrity": f"sha512-{'A' * 86}==",
}


@pytest.mark.parametrize(
    ("change", "path", "unpinned"),
    [
        ({}, "node_modules/@a/b", False),
        ({}, "node_modules/c/node_modules/@a/b", False),
        ({"version": "1.2.8"}, "node_modules/@a/b", True),
        ({"version": None}, "node_modules/@a/b", True),
        ({"name": "left-pad"}, "node_modules/@a/b", True),
        ({}, "node_modules/alias", True),
        ({}, "node_modules/@node_modules/@a/b", True),
        ({}, "node_modules/x/../node_modules/@a/b", True),
        ({}, "xnode_modules/@a/b", True),
        ({"resolved": "https://example.com/b-1.2.0.tgz"}, "node_modules/@a/b", True),
        ({"resolved": None}, "node_modules/@a/b", True),
        ({"integrity": "sha1-x"}, "node_modules/@a/b", True),
        ({"integrity": "sha512-"}, "node_modules/@a/b", True),
        ({"link": True, "resolved": "b"}, "node_modules/@a/b", True),
    ],
)
def test_a_lock_entry_that_names_another_archive_is_refused(change, path, unpinned):
    lock = json.dumps({"packages": {"": {}, path: _HONEST_ENTRY | change}})
    assert bool(_unpinned_packages(lock)) is unpinned


@pytest.mark.parametrize(
    "version", ["1.2.8/../b-1.2.0", "1.2.0.tgz#", "1.2%2E0", "1.2.0?", "latest"]
)
def test_a_lock_entry_with_no_plain_version_is_refused(version):
    """An address that npm normalises to another archive is refused, also where
    it holds the version that the entry states."""
    resolved = f"https://registry.npmjs.org/@a/b/-/b-{version}.tgz"
    entry = _HONEST_ENTRY | {"version": version, "resolved": resolved}
    lock = json.dumps({"packages": {"node_modules/@a/b": entry}})
    assert _unpinned_packages(lock) == ["node_modules/@a/b"]


def test_a_path_that_npm_reads_as_a_scoped_name_is_refused():
    """npm reads ``node_modules/@node_modules/b`` as the package
    ``@node_modules/b``, so the archive of ``b`` is not its own."""
    entry = _HONEST_ENTRY | {"resolved": "https://registry.npmjs.org/b/-/b-1.2.0.tgz"}
    packages = {"node_modules/b": entry, "node_modules/@node_modules/b": entry}
    lock = json.dumps({"packages": packages})
    assert _unpinned_packages(lock) == ["node_modules/@node_modules/b"]
