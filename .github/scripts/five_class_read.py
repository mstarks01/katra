"""Refuse a pull request that changes a code path and states no five-class read.

The pre-merge review reads a diff against the five defect classes of
``docs/agents/code-review.md`` and puts the result in the pull request body,
under the heading :data:`HEADING`, with one entry for each class. The author
also reads the classes that come back in fixes before the code exists. The
author puts the answers under the heading :data:`BEFORE_HEADING`, with one
entry for each class of :data:`RECURRING`.
``.github/workflows/five-class.yml`` runs this over each pull request.

A change to a module that decides what a prompt says the code does also needs
a prompt read: the heading :data:`PROMPT_HEADING`, with one entry for each
prompt that the table :data:`TABLE` pairs with the module. A change to a file
with a row in the table :data:`HELD` names each held phrase of that file in
the same section. A change to a file with model text (:func:`changes_model_text`)
gives there, under :data:`CONTRADICTIONS`, the result of the read for
contradictions.

    five_class_read.py <base sha> <head sha>   reads the body from PR_BODY
    five_class_read.py --skeleton [<base sha> <head sha>]
        prints a body with each section and a placeholder entry for each name;
        with the two commits, it adds the prompt read that the change needs
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Literal, NamedTuple, get_args

#: The heading of a section that the body of a change can need.
Heading = Literal["## Before the code", "## Five-class read", "## Prompt read"]

HEADING: Heading = "## Five-class read"

#: The five defect classes, as the class table of ``docs/agents/code-review.md``
#: names them, in its order.
DefectClass = Literal[
    "One rule, two readers",
    "A table with a hole",
    "A shape not listed",
    "A bound predicted, not measured",
    "A fact with no reader",
]
CLASSES: tuple[DefectClass, ...] = get_args(DefectClass)

BEFORE_HEADING: Heading = "## Before the code"

#: A class that comes back in fixes, as the table "The classes that come back
#: in fixes" of ``docs/agents/code-review.md`` names it.
RecurringClass = Literal[
    "A second reader",
    "A claim with no guard",
    "A closed set with no `Literal`",
    "A default only a test omits",
    "A type that says the wrong thing",
    "A name for the wrong thing",
    "Unbounded work",
    "Data that becomes a command",
    "A state with no end",
    "One account that blocks another",
]

#: Each class that comes back in fixes, in the order of its table.
RECURRING: tuple[RecurringClass, ...] = get_args(RecurringClass)

#: The paths that hold code or model content, as ``fnmatch`` patterns, where
#: ``*`` also matches ``/``. ``tests/`` is one: the lints and gates live there,
#: and a test can pass on broken code (#1824). ``config/``, ``domains/`` and
#: ``diagram_reader/`` are read by the analysis, and each path that a live
#: workflow sweeps must be one (``tests/test_five_class_read.py`` holds them
#: together). ``AGENTS.md``, ``CLAUDE.md`` and the folders of ``.claude/`` that
#: hold skills, agents, commands and hooks instruct or run the coding agents, as
#: a prompt instructs a model. A change to any other path, such as a doc or a
#: ledger row, needs no five-class read.
CODE_PATHS = (
    "src/*",
    "webapp/*",
    "evals/harness/*",
    "evals/*.py",
    "prompts/*",
    "evals/prompts/*",
    "frameworks/*",
    "domains/*",
    "config/*",
    "diagram_reader/*",
    "image_decoder/*",
    "rule_engine/*",
    "tests/*",
    ".githooks/*",
    ".github/workflows/*",
    ".github/scripts/*",
    "pyproject.toml",
    "uv.lock",
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/skills/*",
    ".claude/agents/*",
    ".claude/commands/*",
    ".claude/hooks/*",
)

#: The paths that need no security review from the maintainer: the tests, which
#: no install runs, and the prose and the recorded data that no program of the
#: tree runs. A path of :data:`CODE_PATHS` outside the tests needs the review
#: also where it matches one of these. Each path that matches neither needs it
#: too, so a new kind of build or tool file needs it with no entry here.
TEST_PATHS = "tests/*"
# test-only: the prose and data that needs_security_review leaves out
DATA_PATHS = (
    TEST_PATHS,
    "*.md",
    "LICENSE*",
    "NOTICE",
    "docs/*.csv",
    "docs/*.tsv",
    "evals/*.csv",
    "evals/*.json",
    "evals/*.jsonl",
    "evals/*.log",
    "evals/*.mmd",
    "evals/*.patch",
    "evals/*.png",
    "evals/*.tsv",
    "evals/*.txt",
)

#: The GitHub login of the maintainer. The maintainer's own pull request needs a
#: security review only for the paths that :func:`needs_security_review` names,
#: and the ``Ledger`` workflow lets no other author change a budget grant.
# test-only: the author for whom needs_security_review reads the paths
MAINTAINER = "mstarks01"

PROMPT_HEADING: Heading = "## Prompt read"

#: The table that pairs each prompt with the modules that decide what it says,
#: beside this script. :func:`main` reads the base branch's copy, as the
#: workflow runs the base branch's copy of this script.
TABLE = Path(__file__).with_name("prompt_outcomes.toml")

#: The placeholder in a module pattern or a prompt path that stands for a
#: framework package's directory name. A changed path fills it, so a package
#: that lands later is paired with its own text with no edit to the table.
PACKAGE = "{package}"

#: The folders that hold the model text, as ``fnmatch`` patterns. A disclaimer of
#: a package goes to the report and to no model, and it stands in one of them, so
#: a change to it counts too. ``tests/test_five_class_read.py`` holds the folders
#: to ``MODEL_TEXT`` of ``tests/source_tree.py``. The data files of a framework
#: folder count too: they hold the questions of the **Candidate** rules and the words
#: of a catalog, and they select the notes that a lane reads.
MODEL_TEXT = (
    "prompts/*",
    "frameworks/*",
    "domains/*",
)

#: The entry of a prompt read that gives the result of the read for
#: contradictions, by the skill ``prompt-contradictions``.
CONTRADICTIONS = "Contradictions"

#: The table of held wording and known conflicts in model text, beside this
#: script. :func:`main` reads the base branch's copy, as it does for :data:`TABLE`.
HELD = Path(__file__).with_name("held_wording.toml")

#: A rule that a held row may name.
HeldRule = Literal["spend", "money", "element-term", "boundary-term"]

#: Each rule a held row may name, against what the rule is.
# test-only: a person reads it, and a test holds its keys to the held rows.
RULES: dict[HeldRule, str] = {
    "spend": "the SPEND lint of tests/test_history_prose_lints.py",
    "money": "the MONEY lint of tests/test_history_prose_lints.py",
    "element-term": (
        "the GLOSSARY.md Element entry: code, model text and pages say element, and"
        " none of them says part"
    ),
    "boundary-term": (
        "the GLOSSARY.md Boundary Crossing entry: an undecidable crossing does"
        " not establish that a flow crosses a boundary"
    ),
}


class Section(NamedTuple):
    """A section that the body of a change holds."""

    #: The names the section lists, where :attr:`from_change` is false.
    names: tuple[str, ...]
    #: What the check prints when the body holds the section.
    holds: str
    #: What the check prints when the body lacks it, with ``{lacking}`` for
    #: what :func:`missing` names and ``{names}`` for the names it lists.
    lacks: str
    #: Whether the section lists the names that :func:`to_read` gives for the
    #: change in place of :attr:`names`.
    from_change: bool = False


#: Each section that a change to a code path can need, by heading, in the order
#: of the body. :func:`needed` reads it for the check and for the skeleton.
SECTIONS: dict[Heading, Section] = {
    BEFORE_HEADING: Section(
        RECURRING,
        "The body holds the step before the code.",
        "The pull request changes a code path, and its body lacks: {lacking}."
        f" Add a {BEFORE_HEADING!r} section with one entry for each class of"
        ' "The classes that come back in fixes" in docs/agents/code-review.md:'
        " the search you ran and its result.",
    ),
    HEADING: Section(
        CLASSES,
        "The body holds a five-class read.",
        "The pull request changes a code path, and its body lacks: {lacking}."
        f" Add a {HEADING!r} section with one entry for each class of"
        " docs/agents/code-review.md.",
    ),
    PROMPT_HEADING: Section(
        (),
        "The body holds a prompt read.",
        "The pull request changes a model text, a module that decides what a"
        " prompt says, or a file with held wording, and its body lacks:"
        " {lacking}."
        f" Add a {PROMPT_HEADING!r} section with one entry for each of {{names}}."
        " The entry for a held phrase says what the pull request did with it:"
        " changed it by a measured change, with the ledger row, or kept it"
        f" ({HELD.name}). The entry {CONTRADICTIONS!r} gives the result of the"
        " skill prompt-contradictions on the change.",
        from_change=True,
    ),
}


def needed(prompts: Sequence[str]) -> dict[Heading, Sequence[str]]:
    """Each section of :data:`SECTIONS` with a name to list, against its names.
    ``prompts`` fills each section whose names come from the change."""
    filled = {
        heading: prompts if section.from_change else section.names
        for heading, section in SECTIONS.items()
    }
    return {heading: names for heading, names in filled.items() if names}


def readers(table: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """Each module pattern against the prompts it decides, from the table.

    An ``outcome`` row pairs each of its modules with its prompt; a ``reader``
    row pairs its module with each of its prompts.
    """
    pairs: dict[str, set[str]] = defaultdict(set)
    for outcome in table.get("outcome", ()):
        for module in outcome["modules"]:
            pairs[module].add(outcome["prompt"])
    for reader in table.get("reader", ()):
        pairs[reader["module"]].update(reader["prompts"])
    return {module: tuple(sorted(prompts)) for module, prompts in sorted(pairs.items())}


def package_of(path: str, pattern: str) -> str | None:
    """The package name ``path`` fills ``pattern``'s placeholder with: the empty
    string for a pattern with none, or None where ``path`` does not match."""
    head, placeholder, _ = pattern.partition(PACKAGE)
    if not placeholder:
        return "" if fnmatchcase(path, pattern) else None
    name = path.removeprefix(head).split("/", 1)[0]
    filled = pattern.replace(PACKAGE, name)
    return name if path.startswith(head) and fnmatchcase(path, filled) else None


def prompts_to_read(
    paths: Iterable[str], pairs: Mapping[str, Iterable[str]], root: Path = Path()
) -> list[str]:
    """Each prompt that ``pairs`` names for a path in ``paths`` and that is on
    disk under ``root``. A package text the package does not carry, such as a
    severity rubric for a record that grades nothing, is not asked for, and a
    prompt that another named glob covers is asked for once, under the glob."""
    paths = list(paths)
    named = {
        prompt.replace(PACKAGE, name)
        for pattern, prompts in pairs.items()
        for name in {package_of(path, pattern) for path in paths}
        if name is not None
        for prompt in prompts
    }
    return sorted(
        prompt
        for prompt in named
        if any(root.glob(prompt))
        and not any(other != prompt and fnmatchcase(prompt, other) for other in named)
    )


def held_phrases(paths: Iterable[str], table: Mapping[str, Any]) -> list[str]:
    """Each phrase that a held row of ``table`` holds in a file in ``paths``."""
    changed = set(paths)
    return [row["phrase"] for row in table.get("held", ()) if row["file"] in changed]


def changes_model_text(paths: Iterable[str], table: Mapping[str, Any]) -> bool:
    """Whether a path in ``paths`` holds model text: it matches one of
    :data:`MODEL_TEXT`, or a held row or a conflict row of ``table`` names it.

    A Python string that enters a request counts only where a row names its
    file. LIMIT: this check cannot tell another Python file with such a string.
    ``python -m tests.prompt_requests --holds <file>`` can.
    """
    rows = [
        *table.get("held", ()),
        *(quote for row in table.get("conflict", ()) for quote in row["quotes"]),
    ]
    named = {row["file"] for row in rows}
    return any(
        path in named or any(fnmatchcase(path, pattern) for pattern in MODEL_TEXT)
        for path in paths
    )


#: An HTML comment, closed or open to the end of the body. GitHub does not
#: render it.
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)

#: A line that opens or closes a fenced code block.
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")

#: A list marker at the end of an entry, which belongs to the next entry.
_NEXT_MARKER = re.compile(r"(?:\d+[.)]|[-+])\s*$")


#: The text of each entry in a skeleton. :func:`missing` does not read an HTML
#: comment, so it names each entry that still holds only this text.
PLACEHOLDER = "<!-- the search or the read, and its result -->"


def skeleton(sections: Mapping[Heading, Iterable[str]]) -> str:
    """A body with each heading of ``sections`` and, under it, an entry that
    holds :data:`PLACEHOLDER` for each of its names."""
    return "\n\n".join(
        "\n".join([heading, "", *(f"- {name}: {PLACEHOLDER}" for name in names)])
        for heading, names in sections.items()
    )


def changes_code(paths: Iterable[str]) -> bool:
    """Whether a path in ``paths`` matches one of :data:`CODE_PATHS`."""
    return any(fnmatchcase(path, pattern) for path in paths for pattern in CODE_PATHS)


# test-only: the merge gate rule of AGENTS.md, which no code of this repository applies
def needs_security_review(
    paths: Iterable[str], *, author: str, from_fork: bool
) -> bool:
    """Whether a pull request that changes ``paths`` needs a security review
    before its merge. ``paths`` holds every changed path and both names of a
    rename, as :func:`changed_paths` gives them. ``author`` is the GitHub login
    that opened the pull request, and ``from_fork`` says whether its head is in
    another repository.

    A pull request from a fork or from an author who is not
    :data:`MAINTAINER` needs one for every change: a program or a model can
    read a data file or a page of prose, and the maintainer did not write it.
    The maintainer's own pull request needs one unless each path is a test, or
    is prose or recorded data (:data:`DATA_PATHS`) outside
    :data:`CODE_PATHS`.
    """
    if from_fork or author != MAINTAINER:
        return True
    return any(
        not fnmatchcase(path, TEST_PATHS)
        and (
            changes_code([path])
            or not any(fnmatchcase(path, pattern) for pattern in DATA_PATHS)
        )
        for path in paths
    )


def rendered(body: str) -> list[str]:
    """The lines of ``body`` that GitHub renders as prose: no HTML comment and no
    fenced code block."""
    lines = []
    fence = None
    # CommonMark ends a line at "\n", "\r\n" or "\r", and at nothing else.
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    for line in _COMMENT.sub("", text).split("\n"):
        opener = _FENCE.match(line)
        if fence is None and opener:
            fence = opener.group(1)
        elif fence is not None:
            closer = line.strip()
            if closer.startswith(fence) and not closer.strip(fence[0]):
                fence = None
        else:
            lines.append(line)
    return lines


def section(body: str, heading: str) -> str | None:
    """The rendered text under ``heading`` up to the next heading of its
    level, or None."""
    lines = rendered(body)
    starts = [index for index, line in enumerate(lines) if line.rstrip() == heading]
    if not starts:
        return None
    rest = lines[starts[0] + 1 :]
    end = next(
        (index for index, line in enumerate(rest) if re.match(r"#{1,2} ", line)),
        len(rest),
    )
    return "\n".join(rest[:end])


def missing(body: str, heading: str, names: Iterable[str]) -> list[str]:
    """What the body lacks: the heading, each name its section does not name,
    and each name with no text between it and the next entry.

    Asterisks and backticks are dropped from the section and from each name,
    because Markdown uses them for bold text and for code, and a prompt path
    uses an asterisk for a glob.
    """
    names = tuple(names)
    text = section(body, heading)
    if text is None:
        return [heading]
    folded = " ".join(_folded(text).split())
    found = sorted(
        (folded.find(_folded(name)), name) for name in names if _folded(name) in folded
    )
    ends = [start for start, _ in found[1:]] + [len(folded)]
    empty = {
        name
        for (start, name), end in zip(found, ends)
        if not re.search(
            r"\w", _NEXT_MARKER.sub("", folded[start + len(_folded(name)) : end])
        )
    }
    named = {name for _, name in found}
    return [
        name if name not in named else f"text after {name}"
        for name in names
        if name not in named or name in empty
    ]


def _folded(text: str) -> str:
    """``text`` with no asterisk and no backtick, casefolded, as :func:`missing`
    compares a section and a name."""
    return text.replace("*", "").replace("`", "").casefold()


def merge_base(base: str, head: str) -> str:
    """The one commit where ``head`` left ``base``: the start of each comparison
    of a pull request. Two commits that have no merge base or more than one
    stop the check, because a comparison from one of two merge bases can hide a
    changed file."""
    found = subprocess.run(
        ["git", "merge-base", "--all", "--end-of-options", base, head],
        capture_output=True,
        text=True,
        check=False,
    )
    # Git exits with 1 where the commits have no merge base.
    if found.returncode not in (0, 1):
        raise SystemExit(
            f"Git cannot compare {base} and {head}: {found.stderr.strip()}"
        )
    commits = found.stdout.split()
    if len(commits) != 1:
        raise SystemExit(
            f"{base} and {head} have {len(commits)} merge bases, and a pull"
            " request needs exactly one. Rebase the branch onto its base branch,"
            " and push it again."
        )
    return commits[0]


def changed_paths(base: str, head: str) -> list[str]:
    """Each path the pull request changes, from the :func:`merge_base` of the two
    commits. A rename lists both its old and its new path. No git configuration
    and no ``.gitmodules`` of the pull request hides a submodule entry."""
    listed = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "--no-renames",
            "--ignore-submodules=none",
            "-z",
            "--end-of-options",
            merge_base(base, head),
            head,
            "--",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [path for path in listed.split("\0") if path]


def text_at(commit: str, path: str) -> str | None:
    """The text of ``path`` at ``commit``, or ``None`` where git cannot show it."""
    shown = subprocess.run(
        ["git", "show", "--end-of-options", f"{commit}:{path}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return None if shown.returncode else shown.stdout


def paths_at(commit: str) -> list[str]:
    """The path of each file that ``commit`` holds."""
    listed = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", "--end-of-options", commit],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [path for path in listed.split("\0") if path]


def table_text(base: str, table: Path) -> str:
    """The text of ``table`` at ``base``. A base that holds no copy stops the
    check with an error that names the table."""
    path = f".github/scripts/{table.name}"
    text = text_at(base, path)
    if text is None:
        raise SystemExit(
            f"The base commit {base} holds no {path}, so the check cannot read it"
        )
    return text


def to_read(base: str, paths: Iterable[str]) -> list[str]:
    """Each entry that a change to ``paths`` needs in a prompt read, from the
    base branch's copy of both tables: each prompt, each held phrase, and
    :data:`CONTRADICTIONS` where the change is to model text."""
    paths = list(paths)
    held = tomllib.loads(table_text(base, HELD))
    return [
        *prompts_to_read(paths, readers(tomllib.loads(table_text(base, TABLE)))),
        *held_phrases(paths, held),
        *([CONTRADICTIONS] if changes_model_text(paths, held) else []),
    ]


#: What the check prints for a wrong argument list.
USAGE = (
    "usage: five_class_read.py <base sha> <head sha>"
    " | five_class_read.py --skeleton [<base sha> <head sha>]"
)


def main(argv: list[str]) -> int:
    skeleton_only = argv[:1] == ["--skeleton"]
    commits = argv[1:] if skeleton_only else argv
    if len(commits) not in ((0, 2) if skeleton_only else (2,)):
        raise SystemExit(USAGE)
    if not commits:
        print(skeleton(needed(())))
        return 0
    base, head = commits
    paths = changed_paths(base, head)
    if skeleton_only:
        print(skeleton(needed(to_read(base, paths))))
        return 0
    if not changes_code(paths):
        print("The pull request changes no code path, so it needs no five-class read.")
        return 0
    body = os.environ.get("PR_BODY", "")
    status = 0
    for heading, names in needed(to_read(base, paths)).items():
        lacking = missing(body, heading, names)
        if lacking:
            print(
                SECTIONS[heading].lacks.format(
                    lacking="; ".join(lacking), names=", ".join(names)
                ),
                file=sys.stderr,
            )
            status = 1
        else:
            print(SECTIONS[heading].holds)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
