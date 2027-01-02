"""Which modules may import a module, read over the source tree.

Each check reads the named set :data:`tests.source_tree.PYTHON`, so a module
added under a subpackage is read like a module at the top of the package.
"""

from __future__ import annotations

import ast
import pkgutil
import re
import sys
import tomllib
from importlib.metadata import packages_distributions

import pytest

import katra
from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    EXPERIMENTS_LEFT_OUT,
    PACKAGE_ROOT_LEFT_OUT,
    PYTHON,
    TESTS,
    declared_subset,
    guide_files,
    imported_modules,
    imports,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: The parts of :data:`~tests.source_tree.PYTHON` that the wheel does not ship.
NOT_THE_WHEEL: dict[str, str] = dict.fromkeys(
    ("webapp", "evals", "examples", ".github/scripts"),
    "the wheel ships only src/katra, so its dependencies declare"
    " only what that package imports",
)

#: The parts of :data:`~tests.source_tree.PYTHON` that are no code path of a
#: job, with the reason.
NOT_A_JOB: dict[str, str] = {
    "evals": (
        "an eval tool counts what the rules fire to measure a job, and writes"
        " no finding of the job it measures"
    ),
}


def _importers(module: str, left_out: dict[str, str]) -> set[str]:
    """Each file of the set, less ``left_out``, that imports ``module`` in any
    spelling, relative to the root (:func:`~tests.source_tree.imported_modules`)."""
    package = module.partition(".")[0]
    root = REPO_ROOT / "src" if package == "katra" else REPO_ROOT
    return {
        path.relative_to(REPO_ROOT).as_posix()
        for path in declared_subset(source_files(*PYTHON), left_out)
        if module in imported_modules(path, package, root)
    }


def test_every_distribution_the_package_imports_is_declared():
    """A dependency you rely on but do not declare is one a bump can remove.

    `pyproject.toml` records this case for `cryptography`. `anyio`,
    `starlette` and `google-genai` are each imported by name, so each is
    declared rather than left to arrive transitively.

    The import name is not the distribution name -- `jwt` is PyJWT, `google` is
    three separate distributions -- so this asks `packages_distributions()`
    rather than guessing, and accepts a top-level name when ANY distribution
    providing it is declared.
    """
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    # An extra declares its packages too: the `sql` store imports SQLAlchemy
    # only where a deployment installs the `sql` extra (ADR 0023).
    extras = project["project"]["optional-dependencies"].values()

    def normalized(name: str) -> str:
        """A distribution name as PEP 503 compares it: `typing-extensions`
        and `typing_extensions` are one name."""
        return re.sub(r"[-_.]+", "-", name).lower()

    declared = {
        normalized(re.split(r"[<>=\[]", spec)[0].strip())
        for spec in [
            *project["project"]["dependencies"],
            *(spec for extra in extras for spec in extra),
        ]
    }
    provides = packages_distributions()

    imported: set[str] = set()
    for source in declared_subset(source_files(*PYTHON), NOT_THE_WHEEL):
        for node in ast.walk(parse(source)):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])

    assert "litellm" in imported, "the import scan found nothing; it is broken"
    assert "litellm" in declared, "the dependency read found nothing; it is broken"

    undeclared = sorted(
        name
        for name in imported - sys.stdlib_module_names - {"katra"}
        if name in provides
        and not any(normalized(dist) in declared for dist in provides[name])
    )

    assert not undeclared, (
        f"imported but not declared in pyproject.toml: {undeclared}"
        " — a transitive bump can remove these from under the code that calls them"
    )


def test_no_document_is_reachable_from_the_evidence_seam():
    """Retrieval feeds the prompt and stops there.

    The importers of ``knowledge`` are ``preparation`` (which composes the prompt
    blocks) and nothing else — in particular not ``evidence.py``, which
    builds the closed set of citable facts, and not ``critic.py``, which
    resolves what a finding rests on. There is no code path by which a
    retrieved document could become a Ground.
    """
    assert _importers("katra.knowledge", {}) == {"src/katra/preparation.py"}


def test_only_the_app_imports_the_analysis_form():
    """The form reads the workspace, and never the other way, so a change of
    the form touches no code that runs a job."""
    assert _importers("webapp.analysis_form", {}) == {"webapp/main.py"}


def test_nothing_outside_the_prompt_seam_reads_a_candidate():
    """No evidence seam, no critic and no report module reads a candidate.

    The importers of ``candidates`` are the module that renders the prompt
    (``preparation``), the graph, which reads the candidates back for a lane in
    target batches, the target batch calls of a lane (``target_batches``), which
    choose the candidates that each call reads, the fan-in that regenerates the
    same candidates for the coverage account (``fan_in``), the accounting itself
    (``coverage``), the ranking of the questions a paused job asks
    (``early_questions``), which orders questions and writes no finding, and the
    rule definitions: the framework registry and the runner of the rules in Rego
    (``rego_rules``), which build a candidate's type and never read one. The
    input of the rules (``rule_input``) and the view of a standard
    (``view_frameworks``) cut a text to the limit of a fact. The
    fan-in also checks which candidates a proposal says it answers, and
    ``report_marks`` puts that statement in words for the report page and the
    Markdown export (ADR 0185). ``framework_views`` shows the candidates of a
    framework that the job did not select, for which no agent wrote a claim.
    Neither the evidence seam, the critic nor the report imports ``candidates``.
    They import the framework registry, which imports it, so this lint holds the
    direct import only.
    """
    package = "src/katra"
    assert _importers("katra.candidates", NOT_A_JOB) == {
        f"{package}/coverage.py",
        f"{package}/early_questions.py",
        f"{package}/fan_in.py",
        f"{package}/framework_views.py",
        f"{package}/graph.py",
        f"{package}/preparation.py",
        f"{package}/report_marks.py",
        f"{package}/target_batches.py",
        f"{package}/frameworks/__init__.py",
        f"{package}/rego_rules.py",
        f"{package}/rule_input.py",
        f"{package}/view_frameworks.py",
    }


def test_nothing_turns_the_context_into_evidence():
    """A pack informed the analysis; it did not ground anything.

    The report's own importers are what keep that true — ``AnalysisContext``
    is built in the graph and read by nobody, so there is no path from a pack
    name or a rule ID to a ``Ground``.
    """
    named = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in source_files(*PYTHON)
        if "AnalysisContext" in path.read_text(encoding="utf-8")
    }
    assert named == {
        "src/katra/graph.py",
        "src/katra/report.py",
    }


#: The import names that the ``sql`` extra brings (ADR 0023).
SQL_EXTRA = ("sqlalchemy", "aiosqlite", "asyncpg", "alembic")

_IMPORT_WITHOUT = """
import importlib.abc
import sys


class Blocked(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.partition(".")[0] in {blocked!r}:
            raise ImportError(f"{{name}} is blocked")


sys.meta_path.insert(0, Blocked())
import katra

print(katra.create_app.__name__)
"""


def test_the_package_imports_without_the_sql_extra():
    """ADR 0023: the ``sql`` extra is optional, so ``import katra`` reads no
    module of it. The account tables import it only where a store is built."""
    import subprocess

    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_WITHOUT.format(blocked=set(SQL_EXTRA))],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
        env={"PYTHONPATH": str(REPO_ROOT / "src")},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "create_app"


#: The name of each module and subpackage of ``katra``.
_KATRA_MODULES = frozenset(
    module.name for module in pkgutil.iter_modules(katra.__path__)
)


def _shadows(node: ast.ImportFrom | ast.Import) -> list[str]:
    """Each name that ``node`` binds to a value other than the katra module
    of that name: a table of ``katra.sql_store``, or an alias."""
    shadows = []
    for alias in node.names:
        bound = alias.asname or alias.name.split(".")[0]
        if bound not in _KATRA_MODULES:
            continue
        if isinstance(node, ast.Import):
            itself = alias.name == f"katra.{bound}"
        else:
            itself = node.module == "katra" and alias.name == bound
        from_store = isinstance(node, ast.ImportFrom) and node.module == (
            "katra.sql_store"
        )
        if not itself and (from_store or alias.asname is not None):
            shadows.append(bound)
    return shadows


@pytest.mark.per_file
def test_no_import_binds_a_katra_module_name_to_another_value():
    """An import of a table of ``katra.sql_store``, or an import with an
    alias, binds no katra module name. A table takes the name
    ``<table>_table``. An alias of a katra module to its own name, such as
    ``from katra import auth as auth``, binds that module and passes. A plain
    import from another module is out of scope: it binds the name that the
    other module defines."""
    found = [
        f"{path.relative_to(REPO_ROOT)}:{node.lineno} {name}"
        for path in source_files(*PYTHON, *TESTS)
        for node in ast.walk(parse(path))
        if isinstance(node, ast.ImportFrom | ast.Import)
        for name in _shadows(node)
    ]
    assert found == []


#: An import from the package root in the text of a guide: the names run to the
#: end of the line, or to the closing parenthesis.
_ROOT_IMPORT = re.compile(
    r"^[ \t]*from katra import (?:\(([\w\s,]+)\)|([\w ,]+))", re.MULTILINE
)


def _root_names_of_guide(text: str) -> set[str]:
    """Each name that the text of a guide imports from the package root. An
    alias after ``as`` is no name of the root."""
    return {
        part.split()[0]
        for found in _ROOT_IMPORT.finditer(text)
        for part in (found.group(1) or found.group(2)).split(",")
        if part.strip()
    }


def _root_names_of_module(tree: ast.Module) -> set[str]:
    """Each name that a module imports from the package root, or reads as an
    attribute of ``katra`` after ``import katra``."""
    reads_the_root = imports(tree).get("katra") == "katra"
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "katra":
            found |= {alias.name for alias in node.names}
        elif (
            reads_the_root
            and isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "katra"
        ):
            found.add(node.attr)
    return found


def _root_readers() -> set[str]:
    """Each name that ``README.md`` or a guide under ``docs/`` imports from the
    package root, or that code of the tree outside the package root and the
    experiment scripts imports from it."""
    guides = [
        path
        for path in guide_files()
        if path.relative_to(REPO_ROOT).parts[0] in ("docs", "README.md")
    ]
    code = declared_subset(
        source_files(*PYTHON, *TESTS), {**PACKAGE_ROOT_LEFT_OUT, **EXPERIMENTS_LEFT_OUT}
    )
    return {
        name
        for path in guides
        for name in _root_names_of_guide(path.read_text(encoding="utf-8"))
    } | {name for path in code for name in _root_names_of_module(parse(path))}


def test_each_export_of_the_package_root_has_a_reader():
    """The package root exports a name only where a guide under ``docs/`` or
    ``README.md`` imports it from ``katra``, or code of the tree does."""
    assert sorted(set(katra.__all__) - _root_readers()) == []


def test_the_reader_of_the_package_root_reads_each_form():
    """A guide import on one line or in parentheses names its names, and the
    line after it names none. A module names a root import, an alias and a
    read of ``katra.<name>`` after ``import katra``."""
    guide = (
        "from katra import Engine, Source\nReport is not imported\n"
        "from katra import (\n    Deployment,\n    create_app as app,\n)\n"
    )
    module = ast.parse(
        "import katra\nfrom katra import Report as Held\nkatra.Engine\nother.Source\n"
    )
    unrelated = ast.parse("from katra.engine import Engine\nkatra.Engine\n")

    assert _root_names_of_guide(guide) == {
        "Engine",
        "Source",
        "Deployment",
        "create_app",
    }
    assert _root_names_of_module(module) == {"Report", "Engine"}
    assert _root_names_of_module(unrelated) == set()
