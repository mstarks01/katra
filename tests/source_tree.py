"""The source tree, read once for every lint that walks it.

Several lints list the repository's source files and parse them with ``ast``,
and the dead-code lint parses every file again on each of its fixed-point
passes. This module is the one reader: the file list is built the same way
for every lint, and a parse is cached for the session.

It also holds the named file sets: the one answer to "which files count" for
each kind of file a lint reads, such as the Python the project runs, the test
modules, the lint modules, the prompts and the guides. A lint reads a named set
and applies its own predicate to it. A lint that reads less than a whole set
names what it leaves out, with the reason, through :func:`declared_subset`. Nothing
here judges a file; each lint keeps its own predicates and declarations.
"""

from __future__ import annotations

import ast
import io
import os
import re
import subprocess
import tokenize
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from pathlib import Path

from evals.harness.paths import REPO_ROOT
from katra.frameworks import (
    CRITIC_DOC,
    LANE_CLOSING_DOC,
    LANE_EXEMPLARS_DOC,
    LANE_SKILL_DOC,
    OUTPUT_DOC,
    SEVERITY_RUBRIC_DOC,
)

#: Directory names the repository does not hold, wherever they sit inside it:
#: build and tool caches, git's own store, a coverage report, and a virtual
#: environment or an npm install that may sit inside the tree. Matched against
#: the path relative to :data:`REPO_ROOT`, so a checkout that itself sits under
#: a folder of one of these names still reads its own source.
_SKIPPED = frozenset(
    {
        "__pycache__",
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "htmlcov",
        "node_modules",
    }
)

#: Directory names the repository holds and no lint reads: frozen research
#: probes. A question about whether a file exists still sees them.
_FROZEN = frozenset({"research"})

#: Directories the repository does not hold, by their place rather than by name.
#: ``evals/runs`` holds run artifacts the repository does not track, and a live
#: run leaves its probe scripts beside them, so a lint that reads that directory
#: judges a file the tree does not hold (PR #944). ``.claude/worktrees`` holds whole
#: checkouts at other revisions, while ``.claude/skills`` beside it is tracked
#: prose. ``diagram_reader/dist`` holds the reader's bundle, which ``npm run
#: build`` writes, and the ``target`` of each Rust program what ``cargo
#: build`` writes. Anchored rather than added to :data:`_SKIPPED`, so a future
#: module directory that happens to be called ``runs`` stays under every lint.
_SKIPPED_PATHS = (
    "evals/runs",
    ".claude/worktrees",
    "diagram_reader/dist",
    "image_decoder/target",
    "rule_engine/target",
)

#: Trees whose prose records a state the repository has left, so no prose
#: lint holds them to the live tree. ``docs/research/`` is frozen evidence,
#: and an audit report under ``evals/experiments/`` names the artifacts it read
#: on the day. A lint that
#: reads a kind of prose these trees do not hold adds its own trees to this one.
#: The tree of audit scripts, each of which runs one experiment as it ran on
#: its day.
EXPERIMENTS = "evals/experiments"

FROZEN_PROSE = ("docs/research", EXPERIMENTS)

#: The part of :data:`PYTHON` that a lint of a live rule may leave out, with
#: the reason, keyed for :func:`declared_subset`.
EXPERIMENTS_LEFT_OUT: Mapping[str, str] = {
    EXPERIMENTS: (
        "an audit script there runs one experiment as it ran on its day, so it"
        " records the rule of that day and no live code calls it"
    ),
}

#: The package root, which a lint of the readers of a name leaves out, with the
#: reason, keyed for :func:`declared_subset`.
PACKAGE_ROOT_LEFT_OUT: Mapping[str, str] = {
    "src/katra/__init__.py": (
        "the package root only imports each name of its __all__, and an export"
        " is not a use"
    ),
}

#: The Python the project runs: the service, the web app, every eval tool, the
#: examples and the scripts CI runs. Every Python file the repository tracks
#: sits under one of these roots or under :data:`TESTS`, except the frozen
#: research probes.
PYTHON: tuple[str, ...] = ("src", "webapp", "evals", "examples", ".github/scripts")

#: The parts of :data:`PYTHON` that are not the service, with the reason, keyed
#: for :func:`declared_subset`. The rest of :data:`PYTHON` is the service: the
#: package and its web app, which the image holds and a process of the service
#: runs.
NOT_THE_SERVICE: Mapping[str, str] = dict.fromkeys(
    ("evals", "examples", ".github/scripts"),
    "an eval tool, an example client or a CI script runs from a checkout, and"
    " no process of the service runs it",
)

#: The test modules and the helpers they share.
TESTS: tuple[str, ...] = ("tests",)

#: The shipped configuration the service reads.
CONFIG: tuple[str, ...] = ("config",)

#: The GitHub Actions workflows.
WORKFLOWS: tuple[str, ...] = (".github/workflows",)

#: The git hooks, which carry no suffix.
HOOKS: tuple[str, ...] = (".githooks",)

#: Every file the repository holds.
WHOLE_TREE: tuple[str, ...] = (".",)

#: Every text a model reads: the shared prompt bodies, each framework
#: package's own text and the Domain Packs.
MODEL_TEXT: tuple[str, ...] = ("prompts", "frameworks", "domains")

#: Every prompt a model reads, as ``glob`` patterns from the repository root:
#: the shared bodies, each package's own parts, and each lane's files. A
#: package's ``disclaimer.md`` goes to the report, and its ``cases`` and
#: ``notes`` are retrieved material, so none of them states an outcome.
PROMPTS: tuple[str, ...] = (
    "prompts/*.md",
    *(
        f"frameworks/*/{doc}.md"
        for doc in (
            CRITIC_DOC,
            OUTPUT_DOC,
            SEVERITY_RUBRIC_DOC,
            *sorted({doc for doc in LANE_CLOSING_DOC.values() if doc}),
        )
    ),
    *(f"frameworks/*/lanes/*/{doc}.md" for doc in (LANE_SKILL_DOC, LANE_EXEMPLARS_DOC)),
)

#: The Markdown that is not a guide, by file or tree, with the reason. Every
#: other Markdown file the repository holds is a guide.
NOT_GUIDES: dict[str, str] = {
    "docs/adr": (
        "a decision record states the evidence and the commands of the day it"
        " was decided"
    ),
    "docs/history": "a record of each history rewrite and of the commit IDs it maps",
    **dict.fromkeys(
        FROZEN_PROSE, "frozen prose, which records a state the repository has left"
    ),
    "evals/corpus": (
        "the source text of each eval case and the records of its review sittings"
    ),
    "evals/adversarial/cases": "the source text of each adversarial eval case",
    "evals/calibration_labels": (
        "the records of the calibration review sittings, as each sitting found"
    ),
    "examples/orders.md": "an example system description that a job reads as input",
    **dict.fromkeys(MODEL_TEXT, "text a model reads, which MODEL_TEXT names as a set"),
}

#: The marker that declares a test module a lint: a module that asserts a
#: property of the repository's own text, configuration or syntax trees.
LINT_MARKER = "pytest.mark.lint"

#: The marker of a lint test that gives each file its own verdict, so it can run
#: over a part of the tree. Such a test compares its finds only with the rows whose
#: file is :func:`in_scope`. A verdict can also read a definition in another file.
#: Where only that file changes, the full run in CI finds the failure.
PER_FILE_MARKER = "pytest.mark.per_file"

#: The Git revision that narrows :func:`source_files` to the files that changed
#: since it. :mod:`tests.changed_lints` sets it for the ``per_file`` tests.
CHANGED_SINCE_VAR = "KATRA_LINT_CHANGED_SINCE"

#: A reason shorter than this says nothing a reader can check.
SHORTEST_REASON = 40


def in_scope(name: str) -> bool:
    """Whether this run judges the file ``name``, relative to :data:`REPO_ROOT`:
    each file, or each changed one where :data:`CHANGED_SINCE_VAR` is set."""
    since = os.environ.get(CHANGED_SINCE_VAR)
    return since is None or name in changed_files(since)


def names_a_change(name: str) -> bool:
    """Whether the file ``name`` is :func:`in_scope`, or its text holds the name
    of a changed file with no suffix. A deleted file or symbol breaks a reference
    in a file that did not change, and the reference names the file."""
    if in_scope(name):
        return True
    text = (REPO_ROOT / name).read_text(encoding="utf-8", errors="replace")
    return _changed_names(os.environ[CHANGED_SINCE_VAR]).search(text) is not None


@cache
def _changed_names(since: str) -> re.Pattern[str]:
    """A pattern of each changed file's name with no suffix, as a whole word: the
    folder's name for an ``__init__``."""
    paths = [Path(name) for name in changed_files(since)]
    names = {
        path.parent.name if path.stem == "__init__" else path.stem for path in paths
    }
    return re.compile(rf"\b(?:{'|'.join(map(re.escape, sorted(names))) or '(?!)'})\b")


def source_files(
    *roots: str,
    suffixes: tuple[str, ...] = (".py",),
    judged: Callable[[str], bool] = in_scope,
) -> list[Path]:
    """Every file a lint reads under ``roots`` carrying one of ``suffixes``, less
    each one that ``judged`` leaves out of this run."""
    return [
        path
        for path in held_files(*roots)
        if path.suffix in suffixes
        and not _FROZEN & set(path.relative_to(REPO_ROOT).parts)
        and judged(path.relative_to(REPO_ROOT).as_posix())
    ]


@cache
def changed_files(since: str) -> frozenset[str]:
    """Each file that differs between the merge base with ``since`` and the
    working tree, relative to :data:`REPO_ROOT`: a deleted file, both names of a
    renamed one, an untracked one and a submodule entry that git hides included."""
    differing = _git(
        "diff",
        "--name-only",
        "--no-renames",
        "--ignore-submodules=none",
        "-z",
        merge_base(since),
    )
    untracked = _git("ls-files", "--others", "--exclude-standard", "-z")
    return frozenset(name for name in f"{differing}{untracked}".split("\0") if name)


@cache
def merge_base(since: str) -> str:
    """The commit where the work in the tree left ``since``."""
    return _git("merge-base", "--end-of-options", since, "HEAD").strip()


def text_at(commit: str, name: str) -> str:
    """The text of the file ``name`` at ``commit``, empty where it holds none."""
    if not _git("ls-tree", "--name-only", commit, "--", name):
        return ""
    return _git("show", f"{commit}:{name}")


def _git(*command: str) -> str:
    return subprocess.run(
        ["git", *command],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        check=True,
    ).stdout


def held_files(*roots: str) -> list[Path]:
    """Every file the repository holds under ``roots``, in a stable order.

    The answer to "does this file exist" for a lint, because the disk also
    holds what a checkout accumulates. A skipped directory is pruned, never
    entered.
    """
    found: list[Path] = []
    for root in roots:
        for folder, folders, files in os.walk(REPO_ROOT / root):
            here = Path(folder)
            folders[:] = [name for name in folders if not _skipped(here / name)]
            found.extend(here / name for name in files if name not in _SKIPPED)
    return sorted(found)


def _skipped(directory: Path) -> bool:
    """Is ``directory`` one the repository does not hold, by name or by place?"""
    relative = directory.relative_to(REPO_ROOT)
    return bool(_SKIPPED & set(relative.parts)) or relative.as_posix() in _SKIPPED_PATHS


def module_name(path: Path) -> str:
    """The dotted name that an import gives the source file at ``path``."""
    parts = list(path.relative_to(REPO_ROOT).with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def source_file(dotted: str) -> Path | None:
    """The source file of the module ``dotted`` in this repository, under
    ``src/`` or the repository root, or ``None``. It is the inverse of
    :func:`module_name`."""
    roots = (REPO_ROOT / "src", REPO_ROOT)
    found = (module_file(dotted, root) for root in roots if dotted)
    return next((path for path in found if path is not None), None)


#: The statements that define a name.
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def joined_runs(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Consecutive numbered lines joined into one text, at its first line."""
    runs: list[tuple[int, str]] = []
    for lineno, text in lines:
        if runs and lineno == runs[-1][0] + runs[-1][1].count("\n") + 1:
            runs[-1] = (runs[-1][0], f"{runs[-1][1]}\n{text}")
        else:
            runs.append((lineno, text))
    return runs


def comment_runs(path: Path) -> list[tuple[int, str]]:
    """Each run of comment lines in the Python file at ``path``, joined into
    one text without its ``#`` and ``#:`` marks, at its first line."""
    source = path.read_text(encoding="utf-8")
    comments = [
        (token.start[0], token.string.lstrip("#:").strip())
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]
    return joined_runs(comments)


@cache
def marked_lines(path: Path, mark: str) -> dict[int, str]:
    """The reason after each comment that starts with ``mark``, such as
    ``# test-only:``, in the Python file at ``path``, by the line it marks.

    A comment at the end of a line of code marks that line. A comment on a line
    of its own marks the next line.
    """
    source = path.read_text(encoding="utf-8")
    marked: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and token.string.startswith(mark):
            alone = token.line.lstrip().startswith("#")
            marked[token.start[0] + alone] = token.string.removeprefix(mark).strip()
    return marked


def trailing_comment(line: str, marker: str) -> str | None:
    """The comment that ends a line of code, or None.

    A comment starts at ``marker`` after a space, outside any quote: the text
    before it holds an even count of each quote character. A quote that a
    comment does not close, such as an apostrophe in a plain YAML value, hides
    the comment, so the reader misses a comment rather than reads a string.
    """
    start = line.find(f" {marker}")
    while start != -1:
        before = line[:start]
        if all(before.count(quote) % 2 == 0 for quote in "\"'`"):
            return line[start + 1 + len(marker) :].strip()
        start = line.find(f" {marker}", start + 1)
    return None


def line_comments(path: Path, marker: str) -> list[tuple[int, str]]:
    """Every run of full-line ``marker`` comments in one file, and every comment
    that ends a line of code, at its line."""
    full: list[tuple[int, str]] = []
    trailing: list[tuple[int, str]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith(marker):
            full.append((lineno, line.strip().removeprefix(marker).strip()))
        elif (comment := trailing_comment(line, marker)) is not None:
            trailing.append((lineno, comment))
    return joined_runs(full) + trailing


_BLOCK_COMMENT = re.compile(r"/\*(.*?)\*/|<!--(.*?)-->", re.DOTALL)


def block_comments(path: Path) -> list[tuple[int, str]]:
    """Every ``/* */`` and ``<!-- -->`` comment in one script, page or style
    sheet, at its first line."""
    source = path.read_text(encoding="utf-8")
    return [
        (
            source.count("\n", 0, block.start()) + 1,
            "\n".join(
                line.strip().removeprefix("*").strip()
                for line in block.group(block.lastindex or 0).splitlines()
            ),
        )
        for block in _BLOCK_COMMENT.finditer(source)
    ]


def imports(tree: ast.Module) -> dict[str, str]:
    """Each local name an import in ``tree`` binds, with its dotted target."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                head = alias.name.split(".")[0]
                bound[alias.asname or head] = alias.name if alias.asname else head
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


@cache
def parse(path: Path) -> ast.Module:
    """The parsed module at ``path``, read once per session. Walk it; never edit it."""
    return ast.parse(path.read_text(encoding="utf-8"))


#: The spellings of the flag that is true only for a type checker.
_TYPE_CHECKING = frozenset({"TYPE_CHECKING", "typing.TYPE_CHECKING"})


def module_file(dotted: str, root: Path) -> Path | None:
    """The file of the module ``dotted`` under the folder ``root``, or ``None``."""
    path = root.joinpath(*dotted.split("."))
    for candidate in (path.with_suffix(".py"), path / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def imported_modules(source: Path, package: str, root: Path) -> set[str]:
    """Each module of ``package`` that ``source`` imports, dotted. ``root`` is
    the folder that holds ``package``, and ``source`` is under ``root``.

    A ``from`` import names a module or a name inside one, so each name is
    tried as a submodule and kept only where a file stands behind it. A
    relative import reads from the package of ``source``.

    An import under ``if TYPE_CHECKING:`` never runs, so the walk skips that
    block and reads its ``else`` branch.
    """
    here = source.relative_to(root).parent.parts if source.is_relative_to(root) else ()
    found = set()
    pending: list[ast.AST] = [parse(source)]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.If) and ast.unparse(node.test) in _TYPE_CHECKING:
            pending.extend(node.orelse)
            continue
        pending.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.ImportFrom):
            base = here[: len(here) - node.level + 1] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found |= {f"{module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
    return {
        module
        for module in found
        if (module == package or module.startswith(f"{package}."))
        and module_file(module, root) is not None
    }


def import_closure(sources: Iterable[Path], package: str, root: Path) -> set[str]:
    """Each module of ``package`` that ``sources`` import, at any depth.

    The walk does not read the ``__init__`` of ``package``: it re-exports
    each public name, and a reach of one of them reaches only the module that
    defines it.
    """
    pending: set[str] = set()
    for source in sources:
        pending |= imported_modules(source, package, root)
    reached: set[str] = set()
    while pending:
        module = pending.pop()
        reached.add(module)
        path = module_file(module, root)
        if path is not None and module != package:
            pending |= imported_modules(path, package, root) - reached
    return reached


def closure_files(*scripts: Path) -> set[str]:
    """The files that a run of the modules ``scripts`` of ``tests`` reads,
    relative to :data:`REPO_ROOT`: each script, the ``__init__`` of ``tests``,
    which Python runs first, and the file of each module of ``tests`` that a
    script imports, at any depth. A pytest run reads ``tests/conftest.py`` too,
    so the caller names it as a script. A path filter of a workflow that runs
    the scripts holds each of the files."""
    modules = {"tests", *map(module_name, scripts)} | import_closure(
        scripts, "tests", REPO_ROOT
    )
    return {
        path.relative_to(REPO_ROOT).as_posix()
        for module in modules
        if (path := module_file(module, REPO_ROOT)) is not None
    }


def workflow_paths(text: str, event: str) -> list[str]:
    """The ``paths`` filter of ``event`` in the workflow ``text``, in order."""
    block = re.search(
        rf"^  {event}:\n(?:    .*\n)*?    paths:\n((?:      - .*\n)+)",
        text,
        re.MULTILINE,
    )
    if block is None:
        raise ValueError(f"the workflow has no paths filter for {event}")
    return [line.split("- ", 1)[1].strip() for line in block[1].splitlines()]


def _under(path: Path, places: Iterable[str]) -> str | None:
    """The first of ``places`` that is ``path`` or a tree holding it, or None."""
    relative = path.relative_to(REPO_ROOT).as_posix()
    return next(
        (
            place
            for place in places
            if relative == place or relative.startswith(f"{place}/")
        ),
        None,
    )


def declared_subset(paths: Iterable[Path], left_out: Mapping[str, str]) -> list[Path]:
    """``paths`` less each file under a file or tree that ``left_out`` names.

    The form of a declared subset: a lint that reads less than a named set keys
    each part it leaves out, relative to :data:`REPO_ROOT`, to the reason. A key
    that leaves out no file is stale, and a short reason says nothing, so either
    raises. A file added later under a named set is read unless a key names it.
    """
    thin = [key for key, reason in left_out.items() if len(reason) < SHORTEST_REASON]
    if thin:
        raise ValueError(f"state a reason for leaving out {thin}")
    kept: list[Path] = []
    used: set[str] = set()
    for path in paths:
        place = _under(path, left_out)
        if place is None:
            kept.append(path)
        else:
            used.add(place)
    stale = sorted(key for key in set(left_out) - used if in_scope(key))
    if stale:
        raise ValueError(f"{stale} leave out no file of the set, so drop them")
    return kept


def matching(pattern: str) -> list[Path]:
    """Each file or directory the repository holds that the glob ``pattern``
    names, relative to :data:`REPO_ROOT`. A directory counts when it holds a
    file the repository holds."""
    return sorted(_held_places(REPO_ROOT).intersection(REPO_ROOT.glob(pattern)))


@cache
def _held_places(root: Path) -> frozenset[Path]:
    """Each file the repository holds, and each folder above one, read once per
    session. ``root`` is the :data:`REPO_ROOT` of the call, so a test that
    replaces it gets an answer of its own."""
    return frozenset(
        place for path in held_files(*WHOLE_TREE) for place in (path, *path.parents)
    )


def prompt_files() -> list[Path]:
    """Every prompt a model reads: the files :data:`PROMPTS` matches."""
    return sorted({path for pattern in PROMPTS for path in REPO_ROOT.glob(pattern)})


def guide_files() -> list[Path]:
    """Every guide: each Markdown file the repository holds, less
    :data:`NOT_GUIDES`."""
    return [
        path
        for path in source_files(*WHOLE_TREE, suffixes=(".md",))
        if _under(path, NOT_GUIDES) is None
    ]


def lint_modules() -> list[Path]:
    """Every test module that declares itself a lint with :data:`LINT_MARKER`. It
    parses only the files that hold the marker, because :func:`parse` keeps each
    tree in memory."""
    return [
        path
        for path in source_files(*TESTS)
        if LINT_MARKER in path.read_text(encoding="utf-8")
        and _declares_a_lint(parse(path))
    ]


def helper_modules() -> list[Path]:
    """Every shared test helper: each file of :data:`TESTS` that pytest does not
    collect, so neither a test module nor a ``conftest.py``."""
    return [
        path
        for path in source_files(*TESTS)
        if not path.name.startswith("test_") and path.name != "conftest.py"
    ]


def _declares_a_lint(tree: ast.Module) -> bool:
    """Whether a module-level ``pytestmark`` names :data:`LINT_MARKER`."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "pytestmark"
            for target in node.targets
        ):
            marks = (
                node.value.elts
                if isinstance(node.value, ast.List | ast.Tuple)
                else [node.value]
            )
            return any(ast.unparse(mark) == LINT_MARKER for mark in marks)
    return False
