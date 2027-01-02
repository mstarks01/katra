"""Every path and symbol the prose names, checked against the tree it names them in.

## What this can decide, and what it cannot

A document is right about the code in two independent ways. It **names** things
that exist, and it **says true things** about them. Only the first is decidable.

Nothing here reads a sentence. A lint that tried would repeat the mistake
``tests/test_case_review.py`` records: a mechanical check for a claim asserting
something its own model does not hold fires on 231 of 243 claims, because prose
is *supposed* to use words its subject never uses. Whether a paragraph describes
a function correctly is a reading question, and step 6 is the instrument for it.

So this module answers the narrow question: **does the thing the prose names
exist at all?** That catches the drift a deletion leaves behind — a path that
moved, a symbol that was renamed, a module that was retired — which is the class
that survives a rename because no compiler and no import ever touches prose.

## Two surfaces, one question

Prose lives in two places here. The documents under ``docs/`` and ``evals/``,
and the **docstrings**, which in this repository carry as much design rationale
as the guides do — a module docstring here argues for a decision and names the
things that implement it.

Both are checked, by the same rule and with different notations. A document
names a symbol in backticks; a docstring names one in a Sphinx role,
``:func:``` plus a name, in backticks. A role is the better half of the
bargain: it says *this is a reference* rather than leaving the lint to infer it
from backticks, so an unqualified name is checkable against the module it was
written in, exactly as Sphinx would resolve it.

The docstring half exists because a deleted constant can leave references
behind in its own module, and the prose half does not read Python.

Three other layers cover what this one cannot, and none replaces another:

* ``tests/test_docs_lints.py`` — code blocks generated from ``examples/``. The
  strongest guarantee here and the narrowest: an exact-match include.
* A table checked against its registry, per table. ``test_corpus_lints.py``
  holds the README's proximity column to each ``case.json``, and
  ``test_workflow_lints.py`` holds a workflow path filter to the import closure
  it stands for. These catch a *value* that drifted, which a reference check
  cannot see: a table naming the right file with the wrong entry in it passes
  every check in this module.
* A person reading. Everything else.

## The exception table

A document may name something absent **on purpose**, and that is not a defect to
be fixed. ``docs/agents/domain.md`` says there is no ``GLOSSARY-MAP.md``, which is
a true sentence about an absent file; ``docs/agents/provenance.md`` is a
post-mortem that names the modules a retirement deleted. Forcing either to
resolve would make the lint demand a falsehood.

So :data:`DELIBERATE` carries them, one reason each, and
:func:`test_no_exception_outlives_its_reason` fails when an entry starts
resolving — an exception that outlives its reason is a hole nobody re-opened.
That is ``UNREVIEWED``'s design in ``test_case_review.py``, for the same reason:
a list nobody prunes stops describing anything.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import importlib.util
import os
import re
from functools import cache
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    DEFINITIONS,
    EXPERIMENTS,
    NOT_GUIDES,
    PYTHON,
    TESTS,
    WHOLE_TREE,
    declared_subset,
    held_files,
    in_scope,
    names_a_change,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: A backticked repository path. Anchored on a known extension rather than on
#: a slash, so a bare ``BLESSING.md`` is checked and an ordinary hyphenated
#: word is not.
PATH_REF = re.compile(
    r"`{1,2}([A-Za-z0-9_./-]+\.(?:py|md|toml|json|jsonl|ya?ml|html|txt|cfg))`{1,2}"
)

#: A backticked dotted name inside one of this repository's own packages.
#: Third-party names are out of scope: a lint that resolved them would fail on
#: whatever the lockfile last moved.
SYMBOL_REF = re.compile(
    r"`{1,2}((?:katra|evals|webapp|examples)"
    r"(?:\.[a-z_][a-z0-9_]*)*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)`{1,2}"
)

#: A Sphinx cross-reference role, which is a docstring saying "this is a name"
#: rather than leaving a lint to guess it from backticks. ``~`` is Sphinx's
#: "print only the last part" and says nothing about the target, so it is
#: dropped before resolving.
ROLE_REF = re.compile(
    r":(?:func|data|class|meth|attr|exc|mod|obj|const):`~?([A-Za-z_][A-Za-z0-9_.]*)`"
)

#: A backticked test name, alone or with its class or its file in front. The
#: folder ``tests/`` is no part of the match.
TEST_REF = re.compile(r"`{1,2}(?:tests/)?((?:\w+\.py::)?(?:\w+::)*test_\w+)`{1,2}")

#: The Python whose rationale is worth holding to the same rule. Tests are in: a
#: lint's own docstring explains why it exists, and naming a symbol that has
#: moved makes the explanation harder to follow rather than wrong.
CODE_FILES = source_files(*PYTHON, *TESTS, judged=names_a_change)

#: The parts of :data:`CODE_FILES` whose roles are not resolved, with the
#: reason.
ROLES_LEFT_OUT: dict[str, str] = {
    ".github/scripts": (
        "a CI script is not on the import path, so a role in it has no module"
        " to resolve from"
    ),
}

#: ``(document, reference)`` pairs that name something absent on purpose, each
#: with the reason. Not an exemption list to grow past its reasons — a stale
#: entry fails.
DELIBERATE: dict[tuple[str, str], str] = {
    (
        "src/katra/system_model.py",
        "katra.frameworks.asvs.rules.asvs_precondition",
    ): "the docstring of Process is in the answer schema of the extraction, so"
    " another name changes each request of that model",
    (
        "src/katra/frameworks/requirement.py",
        "katra.frameworks.asvs.catalog.DOCUMENTATION_REQUIREMENTS",
    ): "the docstring of RequirementProposal is in the answer schema of a lane,"
    " so another name changes each request of that model",
    (
        "docs/HTTP-API.md",
        "/etc/katra/logging.json",
    ): "an example log configuration that an operator writes on the host of the"
    " service. The section prints its content, and the repository holds no"
    " deployment files.",
    (
        "docs/Configuration.md",
        "katra-env.yaml",
    ): "the environment file of the Katra container that an operator writes for"
    " the Cloud Run deploy. The section prints its content, and the repository"
    " holds no deployment files.",
    (
        "evals/BLESSING.md",
        "sitting.html",
    ): "the default output of `webapp/offline_sitting.py`, written when a"
    " maintainer generates a page for a reader and never committed. The prose"
    " names what the command writes, so resolving it would mean checking in a"
    " 360 KB copy of the corpus that goes stale the moment a claim file moves.",
    (
        "docs/agents/domain.md",
        "GLOSSARY-MAP.md",
    ): "asserts the file's absence — 'There is no `GLOSSARY-MAP.md`'. Resolving it"
    " would make the sentence false.",
    (
        "tests/test_doc_reference_lints.py",
        "GLOSSARY-MAP.md",
    ): "this module's own docstring, quoting the exception above it.",
    (
        ".claude/skills/quality-audit/templates/experiment-record.md",
        "test_x.py::test_y",
    ): "a placeholder: the template shows the form of a test ID.",
    (
        "tests/conftest.py",
        "test_id",
    ): "a parameter of the module's own code, not a test.",
    (
        "tests/test_image_decoder.py",
        "test_images",
    ): "a test binary of the image decoder, whose source is Rust.",
}


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _sources() -> list[Path]:
    """Every file of this repository's own prose: Markdown, and Python.

    Python is included because a docstring drifts exactly as a guide does, and
    the same backticks mark a reference in both. Matching on backticks is what
    keeps ordinary code out: a path in an expression carries none.

    A decision record and an audit report are left out, with the reasons of
    :data:`~tests.source_tree.NOT_GUIDES`: each names the tree of its day. The
    walk reads no research tree.
    """
    return declared_subset(
        source_files(*WHOLE_TREE, suffixes=(".md", ".py"), judged=names_a_change),
        {place: NOT_GUIDES[place] for place in ("docs/adr", EXPERIMENTS)},
    )


SOURCES = _sources()
#: Every file in the tree, as a repository-relative posix path. Built once,
#: because the suffix reading below is a scan. It is the only answer to "does
#: this file exist": the disk also holds the files the walk skips.
TREE: frozenset[str] = frozenset(_relative(path) for path in held_files(*WHOLE_TREE))


def _resolves(source: Path, ref: str) -> bool:
    """Whether ``ref``, as written in ``source``, names a file in :data:`TREE`.

    Four readings, because the prose uses all four: a path from the repository
    root, the same under ``src/`` where the package lives, a path relative to
    the naming document, and a **suffix** — ``lanes/authentication/skill.md``
    or a bare ``BLESSING.md``.

    The suffix reading is deliberately loose. Demanding a full path in every
    mention would be a style rule wearing a lint's clothes, and this module
    decides existence rather than house style.
    """
    beside = os.path.relpath(os.path.normpath(source.parent / ref), REPO_ROOT)
    readings = {os.path.normpath(ref), os.path.normpath(f"src/{ref}"), beside}
    return bool(readings & TREE) or any(path.endswith(f"/{ref}") for path in TREE)


def _resolves_symbol(ref: str) -> bool:
    """Whether ``ref`` names a module or an attribute of one."""
    try:
        if importlib.util.find_spec(ref) is not None:
            return True
    except (ImportError, ValueError):
        pass
    if "." not in ref:
        return False
    module_name, _, attribute = ref.rpartition(".")
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return False
    return hasattr(module, attribute)


@pytest.mark.parametrize("source", SOURCES, ids=_relative)
@pytest.mark.per_file
def test_every_named_path_exists(source):
    """A path in the prose names a file, or the prose says why it does not."""
    where = _relative(source)
    text = source.read_text(encoding="utf-8", errors="replace")
    broken = sorted(
        {
            ref
            for ref in (match.group(1) for match in PATH_REF.finditer(text))
            if not _resolves(source, ref) and (where, ref) not in DELIBERATE
        }
    )

    assert not broken, (
        f"{where} names files that do not exist: {broken}. Correct the"
        " reference, or — if the prose names an absent thing on purpose — add"
        " it to DELIBERATE in tests/test_doc_reference_lints.py with the"
        " reason."
    )


@pytest.mark.parametrize("source", SOURCES, ids=_relative)
@pytest.mark.per_file
def test_every_named_symbol_imports(source):
    """A dotted name in the prose resolves to a module or one of its attributes."""
    where = _relative(source)
    text = source.read_text(encoding="utf-8", errors="replace")
    broken = sorted(
        {
            ref
            for ref in (match.group(1) for match in SYMBOL_REF.finditer(text))
            if not _resolves_symbol(ref) and (where, ref) not in DELIBERATE
        }
    )

    assert not broken, (
        f"{where} names symbols that do not import: {broken}. A renamed module"
        " or a deleted attribute leaves the prose behind, because nothing else"
        " reads it."
    )


@cache
def _test_names() -> frozenset[str]:
    """Each spelling of each test of the tree: its name, the name with its class,
    and the full ID with its file. Each test module is here by its stem."""
    names = set()
    for path in held_files(*TESTS):
        if path.suffix != ".py":
            continue
        names.add(path.stem)
        body = parse(path).body
        classes = [node for node in body if isinstance(node, ast.ClassDef)]
        for owner, nodes in [("", body), *((f"{c.name}::", c.body) for c in classes)]:
            for node in nodes:
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    test = f"{owner}{node.name}"
                    names |= {node.name, test, f"{path.name}::{test}"}
    return frozenset(names)


@pytest.mark.parametrize("source", SOURCES, ids=_relative)
@pytest.mark.per_file
def test_every_named_test_exists(source):
    """A test that the prose names in backticks is a test of the tree."""
    where = _relative(source)
    text = source.read_text(encoding="utf-8", errors="replace")
    broken = sorted(
        {
            ref
            for ref in TEST_REF.findall(text)
            if ref not in _test_names() and (where, ref) not in DELIBERATE
        }
    )

    assert not broken, (
        f"{where} names tests that do not exist: {broken}. Name the test that"
        " holds the fact now, or remove the claim."
    )


@pytest.mark.parametrize(
    ("name", "exists"),
    [
        ("test_every_named_test_exists", True),
        ("test_doc_reference_lints.py::test_every_named_test_exists", True),
        ("test_doc_reference_lints.py::TestX::test_every_named_test_exists", False),
        ("test_a_retired_name", False),
    ],
)
def test_the_test_scan_reads_each_spelling(name, exists):
    """The scan reads a bare name and a full test ID in either notation, and
    finds a name that the tree does not hold, a wrong class among them."""
    for prose in (f"`{name}` is it", f"``{name}`` is it", f"`tests/{name}` is it"):
        assert TEST_REF.findall(prose) == [name]
    assert (name in _test_names()) is exists


def _module_name(source: Path) -> str:
    """The importable name of a file in one of :data:`CODE_FILES`."""
    relative = source.relative_to(REPO_ROOT)
    parts = list(relative.with_suffix("").parts)
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _member(owner: object, name: str) -> object | None:
    """One attribute of ``owner``, counting the ones that are not attributes.

    A pydantic field and a dataclass field are declared on the class and are not
    on it at runtime -- pydantic moves them to ``model_fields`` and a dataclass
    leaves only an annotation. A reference to one is a reference a reader can
    follow, so a lint that called it broken would be wrong about the majority of
    the fields this repository documents.
    """
    found = getattr(owner, name, None)
    if found is not None:
        return found
    fields = getattr(owner, "model_fields", None)
    if isinstance(fields, dict) and name in fields:
        return fields[name]
    if name in getattr(owner, "__annotations__", {}):
        return owner
    return None


def _walk(root: object, dotted: str) -> bool:
    """Whether ``dotted`` is reachable from ``root``, member by member."""
    target: object | None = root
    for attribute in dotted.split(".") if dotted else []:
        target = _member(target, attribute)
        if target is None:
            return False
    return True


def _resolves_role(ref: str, module_name: str) -> bool:
    """Whether a role's target resolves the way Sphinx would resolve one.

    Four ways, in the order an author means them:

    * an attribute path from the module the reference was written in, which is
      what a bare ``repair_prepared`` means inside ``grounding``;
    * a member of a class that module defines, which is what a bare method name
      means inside that class's own docstring;
    * a builtin, for ``ValueError`` and ``str.format``;
    * a dotted name under its longest importable prefix, which reaches both
      ``difflib.SequenceMatcher`` and a class attribute in another of
      this repository's modules -- ``importlib`` cannot import the class half,
      so the prefix has to be found rather than assumed to be everything before
      the last dot.

    A name none of those reach is the defect: a constant deleted for having no
    reader, still named by the module that defined it.
    """
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return True  # Not this lint's failure to report; the import lint owns it.

    if _walk(module, ref) or _walk(builtins, ref):
        return True
    if "." not in ref and any(
        isinstance(value, type) and _member(value, ref) is not None
        for value in vars(module).values()
    ):
        return True
    parts = ref.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        try:
            prefix = importlib.import_module(".".join(parts[:cut]))
        except ImportError:
            continue
        if _walk(prefix, ".".join(parts[cut:])):
            return True
    # A submodule is not an attribute of its package until something imports it,
    # so `evals.harness.run` needs the spec lookup the path check already uses.
    return _resolves_symbol(ref)


def _code_files() -> list[Path]:
    return declared_subset(CODE_FILES, ROLES_LEFT_OUT)


@pytest.mark.parametrize("source", _code_files(), ids=_relative)
@pytest.mark.per_file
def test_every_role_in_a_docstring_resolves(source):
    """A Sphinx role names something the module can reach.

    Docstrings here carry design rationale, so a role left behind by a deletion
    sends a reader after something that is not there. Nothing else reads them:
    no compiler, no import, and — until this — no lint.
    """
    where = _relative(source)
    module_name = _module_name(source)
    text = source.read_text(encoding="utf-8", errors="replace")
    broken = sorted(
        {
            ref
            for ref in (match.group(1) for match in ROLE_REF.finditer(text))
            if not _resolves_role(ref, module_name) and (where, ref) not in DELIBERATE
        }
    )

    assert not broken, (
        f"{where} names symbols in a role that do not resolve: {broken}. A role"
        " is a promise that the name exists; a deletion that leaves one behind"
        " sends a reader after something that is not there."
    )


def test_the_role_scan_reads_a_real_population():
    """Guards the guard: a pattern that matched nothing would pass vacuously."""
    found = sum(
        len(ROLE_REF.findall(path.read_text(encoding="utf-8", errors="replace")))
        for path in _code_files()
    )

    assert found > 200, (
        f"only {found} roles found across the code trees -- the pattern has"
        " stopped matching the notation these docstrings use"
    )


def test_no_exception_outlives_its_reason():
    """An entry that starts resolving is a hole nobody re-opened."""
    stale = sorted(
        f"{document} -> {ref}"
        for document, ref in DELIBERATE
        if (REPO_ROOT / document).exists()
        and (_resolves(REPO_ROOT / document, ref) or ref in _test_names())
    )

    assert not stale, (
        f"these DELIBERATE entries now resolve and must be removed: {stale}."
        " The reference is no longer an exception, so the lint should be"
        " checking it."
    )


def test_every_exception_names_a_document_that_exists():
    """The table names documents, not ghosts — a renamed guide must be re-entered."""
    missing = sorted(
        document for document, _ in DELIBERATE if not (REPO_ROOT / document).exists()
    )

    assert not missing, f"DELIBERATE names documents that do not exist: {missing}"


def test_every_exception_names_a_reference_its_document_still_makes():
    """An entry whose document no longer names the reference excuses nothing."""
    unused = sorted(
        (document, ref)
        for document, ref in DELIBERATE
        if ref not in (REPO_ROOT / document).read_text(encoding="utf-8")
    )

    assert not unused, f"these DELIBERATE entries excuse nothing; remove them: {unused}"


def test_the_scan_actually_finds_references():
    """Guards the guard: a broken pattern would pass every test above vacuously."""
    paths = sum(
        len(PATH_REF.findall(source.read_text(encoding="utf-8", errors="replace")))
        for source in SOURCES
    )
    symbols = sum(
        len(SYMBOL_REF.findall(source.read_text(encoding="utf-8", errors="replace")))
        for source in SOURCES
    )

    assert paths > 400, f"only {paths} path references found; the pattern is broken"
    assert symbols > 30, (
        f"only {symbols} symbol references found; the pattern is broken"
    )


def test_a_file_the_walk_skips_resolves_nothing(tmp_path, monkeypatch):
    """A name resolves against the tree the walk reads, never against the disk.

    The run archive and a nested worktree hold files the repository does not,
    so a document naming one of them passes here and fails in CI.
    """
    archived = tmp_path / "evals" / "runs" / "job" / "only-here.json"
    archived.parent.mkdir(parents=True)
    archived.touch()
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{__name__}.TREE", frozenset({"docs/guide.md"}))
    guide = tmp_path / "docs" / "guide.md"

    assert not _resolves(guide, "evals/runs/job/only-here.json")
    assert not _resolves(guide, "only-here.json")
    assert _resolves(guide, "guide.md")
    assert _resolves(guide, "docs/guide.md")


#: The index of the regression matrix, and the folder of its area files.
MATRIX = "docs/agents/regression-matrix.md"
MATRIX_AREAS = "docs/agents/regression-matrix"

#: A test ID the regression matrix names: ``file.py::name`` or
#: ``file.py::Class::name``.
_TEST_ID = re.compile(r"`(test_\w+\.py)((?:::\w+)+)`")


def _area_files() -> list[str]:
    """Each file of the folder of area files, relative to :data:`REPO_ROOT`."""
    return sorted(name for name in TREE if name.startswith(f"{MATRIX_AREAS}/"))


@pytest.mark.per_file
def test_each_test_the_regression_matrix_names_exists():
    """Each test the matrix names, by its full ID, is in the tree: a renamed or
    deleted test fails here, and so does a cell that names a test with no file."""
    named = []
    for where in [MATRIX, *_area_files()]:
        text = (REPO_ROOT / where).read_text("utf-8")
        bare = re.findall(r"`(test_\w+)`", text)
        assert bare == [], f"{where}: name each test with its file: {bare}"
        named += [(where, *found) for found in _TEST_ID.findall(text)]
    assert named
    for where, path, parts in named:
        if not (in_scope(where) or in_scope(f"tests/{path}")):
            continue
        scope: list[ast.stmt] = parse(REPO_ROOT / "tests" / path).body
        for part in parts.split("::")[1:]:
            found = [
                node
                for node in scope
                if isinstance(node, DEFINITIONS) and node.name == part
            ]
            assert found, (where, path, part)
            scope = found[0].body if isinstance(found[0], ast.ClassDef) else []


def _table(name: str) -> list[list[str]]:
    """The cells of each row of the one table in the file ``name``, less its header.
    Each line that holds a ``|`` is a line of the table."""
    text = (REPO_ROOT / name).read_text("utf-8")
    lines = [line.strip() for line in text.splitlines() if "|" in line]
    assert not lines or re.fullmatch(r"\|[-|]+\|", "".join(lines[1:2])), (
        f"{name}: the table does not start with its header"
    )
    return [
        [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        for line in lines[2:]
    ]


def _place(name: str) -> str:
    """``name`` in dotted form with no ``src/`` and no ``.py``, so that a file and
    its dotted name are one place."""
    file = name.partition("::")[0].removeprefix("src/").removesuffix(".py")
    return file.replace("/", ".").rstrip(".")


def _places(cell: str) -> list[str]:
    """The :func:`_place` of each name in backticks in ``cell``."""
    return [_place(name) for name in re.findall(r"`([^`]+)`", cell)]


def _holds(entry: str, place: str) -> bool:
    """Whether ``place`` is ``entry`` or is under it."""
    return f"{place}.".startswith(f"{entry}.")


def _area_of(seam: str, areas: dict[str, str]) -> str | None:
    """The area of the first name in ``seam``, by the longest entry of ``areas``
    that holds it, or ``None`` where no entry does."""
    holders = [
        entry for place in _places(seam)[:1] for entry in areas if _holds(entry, place)
    ]
    return areas[max(holders, key=len)] if holders else None


def _index_faults(index: list[list[str]], entries: list[tuple[str, str]]) -> list[str]:
    """Each fault in the rows of the index and in its ``(place, area)`` entries."""
    stray = [row for row in index if len(row) != 3]
    places = [place for place, _ in entries]
    held = [_place(name) for name in TREE]
    twice = sorted({place for place in places if places.count(place) > 1})
    gone = [place for place in places if not any(_holds(place, path) for path in held)]
    unmatched = sorted({area for _, area in entries} ^ set(_area_files()))
    return [
        *(f"{MATRIX}: move this row to its area file: {row}" for row in stray),
        *(f"{MATRIX} names the entry {place} two times" for place in twice),
        *(f"{MATRIX} names {place}, which is not in the tree" for place in gone),
        *(f"{area} is not in both {MATRIX} and the folder" for area in unmatched),
    ]


def _matrix_faults() -> list[str]:
    """Each fault in the place of a row of the regression matrix."""
    index = _table(MATRIX)
    entries = [
        (place, row[0].strip("`"))
        for row in index
        if len(row) == 3
        for place in _places(row[2])
    ]
    faults = _index_faults(index, entries)
    if not _area_files():
        faults.append(f"{MATRIX_AREAS} holds no area file")
    for name in _area_files():
        for row in _table(name):
            if len(row) != 6:
                faults.append(f"{name}: a row has six cells: {row}")
                continue
            area = _area_of(row[3], dict(entries))
            if area is None:
                faults.append(
                    f"{name}: no entry holds the first name of the seam {row[3]}."
                    " Write the full name of the module, or add the module to the"
                    f" table of {MATRIX}: {row[0]}"
                )
            elif area != name:
                faults.append(f"{name}: move this row to {area}: {row[0]}")
    return faults


@pytest.mark.per_file
def test_each_regression_matrix_row_is_in_the_area_of_its_seam():
    """The index names each area file and holds no row. Each row is in the area of
    the first name in its Production seam cell."""
    assert _matrix_faults() == []


@pytest.mark.parametrize(
    ("index_row", "seam", "fault"),
    [
        ("", "`katra.graph.model_nodes`", None),
        ("", "the lanes of `src/katra/graph.py`", None),
        ("", "`webapp/login.py` `_guard`", None),
        ("", "`webapp/static/dom.js` `h`", "move this row to {areas}/scripts.md"),
        (
            "",
            "`katra.added.Added.save`, read by `katra.graph`",
            "add the module to the table",
        ),
        ("", "`SqlJobStore.save`, read by `katra.graph`", "Write the full name"),
        ("", "`katra.graph` | E | T |\nF | P | C | `katra.graph`", "six cells"),
        (
            "| F | P | C | `katra.graph` | E | T |\n",
            "`katra.graph`",
            "move this row to its",
        ),
        (
            "| `{areas}/gone.md` | - | `evals/` |\n",
            "`katra.graph`",
            "gone.md is not in both",
        ),
        ("| `{areas}/one.md` | - | `katra.graph` |\n", "`katra.graph`", "two times"),
        ("| `{areas}/one.md` | - | `frameworks/` |\n", "`katra.graph`", "not in the"),
    ],
)
def test_a_misplaced_regression_matrix_row_is_found(
    tmp_path, monkeypatch, index_row, seam, fault
):
    """The lint names a row in the index, a row in the area of another module, a
    seam whose first name no entry holds, and an entry that the tree does not hold."""
    folder = tmp_path / MATRIX_AREAS
    folder.mkdir(parents=True)
    (tmp_path / MATRIX).write_text(
        "| Area file | What it covers | Modules and files |\n|---|---|---|\n"
        f"| `{MATRIX_AREAS}/one.md` | - | `katra.graph`, `webapp/` |\n"
        f"| `{MATRIX_AREAS}/scripts.md` | - | `webapp/static/` |\n"
        + index_row.format(areas=MATRIX_AREAS)
    )
    header = "| F | P | C | Production seam | E | T |\n|---|---|---|---|---|---|\n"
    (folder / "one.md").write_text(f"{header}| F | P | C | {seam} | E | T |\n")
    (folder / "scripts.md").write_text(header)
    areas = {f"{MATRIX_AREAS}/{name}.md" for name in ("one", "scripts")}
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    held = {"src/katra/graph.py", "webapp/static/dom.js", "evals/README.md"}
    monkeypatch.setattr(f"{__name__}.TREE", frozenset({*held, *areas}))

    faults = _matrix_faults()

    if fault is None:
        assert faults == []
    else:
        assert len(faults) == 1
        assert fault.format(areas=MATRIX_AREAS) in faults[0]


def test_a_regression_matrix_with_no_area_file_is_found(tmp_path, monkeypatch):
    """An empty folder of area files is a fault, also beside an empty index."""
    (tmp_path / MATRIX).parent.mkdir(parents=True)
    (tmp_path / MATRIX).write_text("# Regression matrix\n")
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)
    monkeypatch.setattr(f"{__name__}.TREE", frozenset({MATRIX}))

    assert len(_matrix_faults()) == 1


def test_a_regression_matrix_table_with_no_header_is_found(tmp_path, monkeypatch):
    """The two lines that the lint skips are the header, never two rows."""
    (tmp_path / "area.md").write_text("| F | P | C | `katra.graph` | E | T |\n" * 3)
    monkeypatch.setattr(f"{__name__}.REPO_ROOT", tmp_path)

    with pytest.raises(AssertionError, match="does not start with its header"):
        _table("area.md")
