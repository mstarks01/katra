"""Ruff has no rule for a name nobody calls, so this is that rule.

A private uncalled function passes ruff and mypy for its whole life in the
tree: nothing outside the package can reach it, and nothing inside it does
either. That leaves a name-level
scan as the only thing that finds them.

A text scan is not enough and a dependency is not wanted, matching
``tests/test_workflow_lints.py``'s reasoning about PyYAML. Vulture is the
obvious dependency and it does not fit: this package is pydantic and FastAPI
throughout, so vulture reports every validator, route handler and
``model_post_init`` as unused. A lint whose output an author must filter by
hand is a lint an author stops reading.

So the scan is ``ast`` over the names themselves, and it is narrow in one way
and wide in three others.

**A decorated method stays out of scope.** A framework calls it by name --
every ``@field_validator`` and ``@model_validator`` in the tree is defined and
never called -- and that is the false-positive class above. A method with no
decorator, or only ``@classmethod`` or ``@staticmethod``, is called by code, so
a third lint holds it: its name must be used somewhere. By name, not by class,
because an override is a definition and not a use. ``Claim.rating_of`` and its
STRIDE override lost their one caller and passed both earlier lints.

**Subpackages are in scope.** The scan reads the package recursively, because
``frameworks/`` is where a package's own helpers live.

**Public names are in scope, exported ones too.** ``src/katra/__init__.py``
imports each name in its ``__all__``, and the scan does not read that file, so
an export is not a use. A name that only the export and a test reach ships
nothing, and an export would otherwise hide it from both lints. Every public
name is judged like a private one, in the service as in ``evals/`` and
``webapp/``.
:data:`NAMED_BY_A_LIBRARY` holds the files whose names a library reads by name.
The scripts under ``evals/experiments/`` are out of scope, as a definition and
as a use: each one runs against the commit of its ledger record
(:data:`~tests.source_tree.EXPERIMENTS_LEFT_OUT`).

**A local is not a use.** A parameter, a local variable or a comprehension
target that shares a module-level name hides that name inside its scope, so a
read there is not a use of it, and neither is a keyword argument. An attribute
read is matched by its identifier, because the scan cannot tell
``module.name`` from ``obj.name``: an attribute read that shares the name of a
dead function still hides it.

**A dead cluster is dead.** A map that only a dead function reads looks
referenced, but the code that reads it is itself dead.
One pass cannot see that, so the scan iterates: it drops what it has already
proved dead and asks again, until the answer stops changing. A chain of any
length falls in that many passes.

A name is used if anything reaches it, tests included. The second lint asks the
narrower question: which names does nothing but a test reach? Such a name is
not dead, but nothing ships it either, and each one is a decision -- an
instrument the tests pin so a figure stays current, or a floor that the tests
measure a rule against. Each one carries a ``# test-only: <reason>`` comment at
its definition, at the end of the first line or on the line above it. The lint
refuses a name with no comment, a comment with no reason, a comment on a name
that production code reaches, and a comment that marks no judged name.
"""

from __future__ import annotations

import ast
import io
import os
import tokenize
from collections.abc import Iterable, Iterator, Sequence
from functools import cache
from pathlib import Path

import pytest

from evals.harness.paths import REPO_ROOT
from tests.source_tree import (
    DEFINITIONS,
    EXPERIMENTS_LEFT_OUT,
    PACKAGE_ROOT_LEFT_OUT,
    PYTHON,
    TESTS,
    declared_subset,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: Every file that may legitimately reach a name, including the tests.
SEARCHED = declared_subset(
    source_files(*PYTHON, *TESTS), {**PACKAGE_ROOT_LEFT_OUT, **EXPERIMENTS_LEFT_OUT}
)

#: Where definitions are looked for: the Python the project runs.
SCOPES = declared_subset(source_files(*PYTHON), EXPERIMENTS_LEFT_OUT)

#: Directories under :data:`SCOPES` whose module-level names a library reads by
#: name, with the reason. No code in the tree calls these names, so the lints
#: do not judge them.
NAMED_BY_A_LIBRARY: dict[str, str] = {
    "src/katra/migrations/scripts/versions/": (
        "Alembic loads each revision module and reads revision, down_revision,"
        " branch_labels, depends_on, upgrade and downgrade by name"
    ),
}

#: Where a use counts for the second lint: every searched file but the tests.
PRODUCTION = declared_subset(SCOPES, PACKAGE_ROOT_LEFT_OUT)

#: The assignment shapes a module-level constant takes, judged beside
#: :data:`~tests.source_tree.DEFINITIONS`. A constant is a fact like any other
#: and needs a reader like any other -- and a lint that looked only at ``def``
#: and ``class`` left the whole shape unchecked. Five sat in that gap: a prefix
#: nothing composed, a field name the code read as a literal, a tuple beside
#: the ``Literal`` that already declared it, a rank map built from a tuple
#: nobody indexed, and a version nothing stamped.
_ASSIGNMENTS = (ast.Assign, ast.AnnAssign)


def _assigned_names(node: ast.stmt) -> list[str]:
    """The module-level names one assignment binds, ignoring every other target."""
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        # An annotation with no value declares a type and binds nothing, so it
        # is not a fact anybody could read.
        return [node.target.id] if node.value is not None else []
    return []


def _where(path: Path) -> str:
    """The path of a file from the repository root."""
    return Path(os.path.relpath(path, REPO_ROOT)).as_posix()


def _judged(scopes: Iterable[Path]) -> Iterator[tuple[str, Path, ast.stmt]]:
    """Each module-level name this lint judges, with its file and its statement.

    A dunder is excluded: ``__getattr__`` and friends are called by the
    interpreter, which is the same reason methods are out of scope.
    """
    for path in scopes:
        if _where(path).startswith(tuple(NAMED_BY_A_LIBRARY)):
            continue
        for node in parse(path).body:
            if isinstance(node, DEFINITIONS):
                names = [node.name]
            elif isinstance(node, _ASSIGNMENTS):
                names = _assigned_names(node)
            else:
                continue
            for name in names:
                if not name.startswith("__"):
                    yield name, path, node


def _definitions(scopes: Sequence[Path] = SCOPES) -> dict[str, str]:
    """Every module-level name this lint judges, with where it is defined."""
    return {
        name: f"{_where(path)}:{node.lineno}" for name, path, node in _judged(scopes)
    }


#: The one spelling of the comment that keeps a name that only a test reaches.
_TEST_ONLY = "# test-only:"


@cache
def _test_only_comments(path: Path) -> dict[int, str]:
    """The reason of each test-only comment in one file, at the line it marks.

    A comment at the end of a line of code marks that line. A comment on a line
    of its own marks the next line.
    """
    source = path.read_text(encoding="utf-8")
    marks: dict[int, str] = {}
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and token.string.startswith(_TEST_ONLY):
            line = token.start[0]
            if token.line.lstrip().startswith("#"):
                line += 1
            marks[line] = token.string.removeprefix(_TEST_ONLY).strip()
    return marks


def _first_line(node: ast.stmt) -> int:
    """The first line of a definition, its decorators included."""
    decorators = node.decorator_list if isinstance(node, DEFINITIONS) else []
    return min([node.lineno, *(decorator.lineno for decorator in decorators)])


def marked_reasons(scopes: Sequence[Path] = SCOPES) -> dict[str, str]:
    """The reason of each judged name that a test-only comment marks."""
    reasons: dict[str, str] = {}
    for name, path, node in _judged(scopes):
        reason = _test_only_comments(path).get(_first_line(node))
        if reason is not None:
            reasons[name] = reason
    return reasons


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _parameters(args: ast.arguments) -> set[str]:
    """The names a function or a lambda takes."""
    every = (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
    return {arg.arg for arg in every if arg is not None}


@cache
def _locals(function: ast.FunctionDef | ast.AsyncFunctionDef) -> frozenset[str]:
    """The names ``function`` binds in its own scope: its parameters and each
    name its body binds, less each name it declares ``global``.

    A read of one of these names inside the function reads the local, never
    the module-level name it shares.
    """
    bound = _parameters(function.args)
    declared_global: set[str] = set()
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, DEFINITIONS):
            bound.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, *_COMPREHENSIONS)):
            continue
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            bound.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update(
                alias.asname or alias.name.split(".")[0] for alias in node.names
            )
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            if node.name:
                bound.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound.add(node.rest)
        elif isinstance(node, ast.Global):
            declared_global.update(node.names)
        pending.extend(ast.iter_child_nodes(node))
    return frozenset(bound - declared_global)


def _comprehension_locals(
    node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
) -> set[str]:
    """The names the ``for`` targets of a comprehension bind."""
    return {
        name.id
        for generator in node.generators
        for name in ast.walk(generator.target)
        if isinstance(name, ast.Name)
    }


def _names_read(tree: ast.AST, ignoring: frozenset[str] = frozenset()) -> set[str]:
    """Every module-level name ``tree`` reads, calls, decorates with or imports.

    A definition contributes nothing: ``ast.FunctionDef`` carries its name as a
    plain string rather than an ``ast.Name``, so a helper that only defines
    itself never appears here. That is the whole trick.

    **A binding is not a use, which is what makes the trick hold for a
    constant.** An assignment target *is* an ``ast.Name``, so counting every
    ``Name`` would let ``X = 1`` reach itself and no constant could ever read
    as dead. Store context is excluded for that reason, and an augmented
    assignment is put back by hand: ``X += 1`` binds and reads at one target.

    **A local is not a use.** A parameter, a local variable or a
    comprehension target that shares a module-level name hides that name
    inside its scope, so a read there reads the local. A keyword argument is
    a string on its ``ast.keyword``, never a ``Name``. An attribute read is
    matched by its identifier, because ``module.name`` reads the module's
    name and the scan cannot tell a module from another object.

    ``ignoring`` names definitions already proved dead. Their bodies are skipped
    entirely, so a name only they reach stops looking reached -- which is what
    finds a helper kept alive by its one dead caller.
    """
    used: set[str] = set()

    def visit(node: ast.AST, hidden: frozenset[str]) -> None:
        if isinstance(node, DEFINITIONS) and node.name in ignoring:
            return
        if isinstance(node, _FUNCTIONS):
            for outer in (*node.decorator_list, node.args, node.returns):
                if outer is not None:
                    visit(outer, hidden)
            inner = hidden | _locals(node)
            for statement in node.body:
                visit(statement, inner)
            return
        if isinstance(node, ast.Lambda):
            visit(node.args, hidden)
            visit(node.body, hidden | _parameters(node.args))
            return
        if isinstance(node, _COMPREHENSIONS):
            hidden = hidden | _comprehension_locals(node)
        elif isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Store) and node.id not in hidden:
                used.add(node.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            if node.target.id not in hidden:
                used.add(node.target.id)
        elif isinstance(node, ast.Attribute):
            if not isinstance(node.ctx, ast.Store):
                used.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            used.update(alias.asname or alias.name for alias in node.names)
        for child in ast.iter_child_nodes(node):
            visit(child, hidden)

    visit(tree, frozenset())
    return used


def _used_names(ignoring: frozenset[str], files: Iterable[Path] = SEARCHED) -> set[str]:
    """Every module-level name the files in ``files`` read, by
    :func:`_names_read`."""
    return set().union(*(_names_read(parse(path), ignoring) for path in files))


def unreachable(
    scopes: Sequence[Path] = SCOPES, searched: Sequence[Path] = SEARCHED
) -> dict[str, str]:
    """The names nothing reaches, to a fixed point."""
    definitions = _definitions(scopes)
    dead: frozenset[str] = frozenset()
    while True:
        used = _used_names(ignoring=dead, files=searched)
        found = frozenset(name for name in definitions if name not in used)
        if found == dead:
            return {name: definitions[name] for name in sorted(found)}
        dead = found


def only_a_test_reaches(
    scopes: Sequence[Path] = SCOPES,
    searched: Sequence[Path] = SEARCHED,
    production: Sequence[Path] = PRODUCTION,
) -> dict[str, str]:
    """The names only a test reaches, to a fixed point.

    What :func:`unreachable` reports is left out, so each name is reported by
    one lint. A name reached only by a test-only name is test-only too: the
    ``Sweep`` class that only ``score_sweep`` built fell with it.
    """
    definitions = _definitions(scopes)
    dead = frozenset(unreachable(scopes, searched))
    found = dead
    while True:
        used = _used_names(ignoring=found, files=production)
        unshipped = frozenset(name for name in definitions if name not in used)
        if unshipped == found:
            return {name: definitions[name] for name in sorted(unshipped - dead)}
        found = unshipped


def refused_marks(
    scopes: Sequence[Path] = SCOPES,
    searched: Sequence[Path] = SEARCHED,
    production: Sequence[Path] = PRODUCTION,
) -> dict[str, str]:
    """Each name or line that the test-only rule refuses, with its place and
    the cause.

    A name that only a test reaches needs a test-only comment with a reason. A
    name that production code reaches, or that nothing reaches,
    keeps no such comment. A comment that marks no judged name is refused at
    the line that it marks.
    """
    definitions = _definitions(scopes)
    reported = only_a_test_reaches(scopes, searched, production)
    reasons = marked_reasons(scopes)
    refused = {
        name: f"{location}: only a test reaches it, and it has no comment"
        for name, location in reported.items()
        if name not in reasons
    }
    for name, reason in reasons.items():
        if name not in reported:
            refused[name] = (
                f"{definitions[name]}: the comment is on a name that production"
                " code reaches, or that nothing reaches"
            )
        elif not reason:
            refused[name] = f"{definitions[name]}: the comment gives no reason"
    starts = {(path, _first_line(node)) for _, path, node in _judged(scopes)}
    for path in scopes:
        for line in _test_only_comments(path):
            if (path, line) not in starts:
                refused[f"{_where(path)}:{line}"] = "the comment marks no judged name"
    return refused


def test_no_module_level_name_is_unreachable():
    """The lint itself: every name it judges has something that reaches it."""
    dead = unreachable()

    assert not dead, (
        "these names have no caller anywhere in the repository: "
        f"{[f'{location} {name}' for name, location in dead.items()]}. A name"
        " nothing reaches is dead -- delete it. If it is a seam something"
        " reaches by string, give it a caller a reader can follow. If a library"
        " reads it by name, add its directory to NAMED_BY_A_LIBRARY."
    )


def test_a_name_only_a_test_reaches_carries_its_reason():
    """The second lint: a name that only a test reaches carries a test-only
    comment with a reason, and no other name carries one."""
    refused = refused_marks()

    assert not refused, (
        f"{[f'{name} {cause}' for name, cause in refused.items()]}. Give a name"
        " that only a test reaches a reader outside tests/, or delete it with"
        " its tests, or write '# test-only: <reason>' at the end of the first"
        " line of its definition or on the line above it. Remove the comment"
        " from a name that production code reaches."
    )


#: A planted module, and a planted test that reads its function ``planted``.
_PLANTED_TEST = (
    "from planted import planted\n\n\ndef test_it():\n    assert planted()\n"
)


def _plant(
    tmp_path: Path, module: str, test: str = _PLANTED_TEST
) -> dict[str, list[Path]]:
    """The file sets of the lints over one planted module and one planted test."""
    source = tmp_path / "planted.py"
    source.write_text(module, encoding="utf-8")
    reader = tmp_path / "test_planted.py"
    reader.write_text(test, encoding="utf-8")
    return {"scopes": [source], "searched": [source, reader], "production": [source]}


def test_a_planted_function_with_no_caller_is_unreachable(tmp_path):
    """The first lint finds a planted function that nothing calls."""
    files = _plant(tmp_path, "def planted():\n    return 1\n", test="")

    assert list(unreachable(files["scopes"], files["searched"])) == ["planted"]


def test_a_planted_function_only_a_test_calls_needs_the_comment(tmp_path):
    """With no test-only comment, the second lint refuses the planted function."""
    refused = refused_marks(**_plant(tmp_path, "def planted():\n    return 1\n"))

    assert list(refused) == ["planted"]
    assert refused["planted"].endswith("only a test reaches it, and it has no comment")


@pytest.mark.parametrize(
    "module",
    [
        "# test-only: a reason\ndef planted():\n    return 1\n",
        "def planted():  # test-only: a reason\n    return 1\n",
        (
            "from functools import cache\n\n\n# test-only: a reason\n@cache\n"
            "def planted():\n    return 1\n"
        ),
        (
            "PLANTED = 1  # test-only: a reason\n# test-only: a reason\n"
            "def planted():\n    return PLANTED\n"
        ),
    ],
    ids=["line above", "end of line", "above the decorator", "constant"],
)
def test_a_planted_function_only_a_test_calls_passes_with_the_comment(tmp_path, module):
    """The comment on the first line of the definition, or on the line above
    it, keeps a name that only a test reaches."""
    assert refused_marks(**_plant(tmp_path, module)) == {}


def test_a_comment_on_a_name_that_production_code_reaches_is_refused(tmp_path):
    """A test-only comment on a name that production code reaches is stale."""
    module = (
        "# test-only: a reason\ndef shipped():\n    return 1\n\n\n"
        "if __name__ == '__main__':\n    shipped()\n"
    )
    refused = refused_marks(**_plant(tmp_path, module, test=""))

    assert list(refused) == ["shipped"]
    assert "production code reaches" in refused["shipped"]


@pytest.mark.parametrize(
    ("module", "line"),
    [
        ("# test-only: a reason\n\ndef planted():\n    return 1\n", 2),
        ("class Planted:\n    # test-only: a reason\n    def planted(self): ...\n", 3),
    ],
    ids=["above a blank line", "above a method"],
)
def test_a_comment_that_marks_no_judged_name_is_refused(tmp_path, module, line):
    """A test-only comment that marks no judged name is refused at the line
    that it marks."""
    files = _plant(tmp_path, module, test="Planted\nplanted\n")
    refused = refused_marks(**files)

    marked = f"{_where(files['scopes'][0])}:{line}"
    assert refused[marked] == "the comment marks no judged name"


@pytest.mark.parametrize("comment", ["# test-only:", "# test-only:   "])
def test_a_comment_with_no_reason_is_refused(tmp_path, comment):
    """A test-only comment keeps a name only with a reason."""
    module = f"{comment}\ndef planted():\n    return 1\n"
    refused = refused_marks(**_plant(tmp_path, module))

    assert list(refused) == ["planted"]
    assert refused["planted"].endswith("the comment gives no reason")


def test_a_public_service_name_only_a_test_reaches_is_reported():
    """Positive check on the scope: a public name in the service that only a
    test reaches is judged, and one that the service reads is not."""
    reported = only_a_test_reaches()

    assert reported["PROMPT_SECTION_HEADINGS"].startswith("src/katra/prompts.py:")
    assert "Deployment" in _definitions() and "Deployment" not in reported


def test_an_export_is_not_a_use():
    """Positive check on the roots, on the shape that got through: the package
    root exported a store that only the tests ran, and that import kept the
    store out of both lints."""
    root = REPO_ROOT / "src/katra/__init__.py"

    assert "Deployment" in _names_read(parse(root))
    assert root not in SEARCHED and root not in PRODUCTION


def test_a_use_in_a_test_is_not_a_production_use():
    """Positive check on the roots: a name only this file calls is seen by the
    full walk and not by the production walk."""
    everywhere = _used_names(ignoring=frozenset())
    shipped = _used_names(ignoring=frozenset(), files=PRODUCTION)

    assert shipped <= everywhere
    assert "unreachable" in everywhere and "unreachable" not in shipped


def test_a_local_that_shares_a_name_is_not_a_use():
    """Positive check on the scopes: a module-level name with no caller stays
    unreached when a parameter has the same name.

    A parameter, a local, a comprehension target, a closure's free name and a
    keyword argument read no module-level name. An import, a call, an
    attribute read, a ``global`` name, an annotation and a default do.
    """
    hidden = ast.parse(
        "def payload(case, structural_issues):\n"
        "    return {'issues': list(structural_issues)}\n"
        "def local():\n"
        "    gate = 1\n"
        "    return gate\n"
        "def target():\n"
        "    return [row for row in range(3)]\n"
        "def keyword():\n"
        "    return dict(spare=1)\n"
        "def closure(inner):\n"
        "    return lambda: inner\n"
    )
    read = ast.parse(
        "from m import imported\n"
        "def call():\n"
        "    return called()\n"
        "def attribute(obj):\n"
        "    return obj.attribute_read\n"
        "def declared():\n"
        "    global counter\n"
        "    counter += 1\n"
        "def annotated(value: Annotation = default):\n"
        "    return value\n"
    )

    assert not {"structural_issues", "gate", "row", "spare", "inner"} & _names_read(
        hidden
    )
    assert {
        "imported",
        "called",
        "attribute_read",
        "counter",
        "Annotation",
        "default",
    } <= _names_read(read)


def test_the_lint_covers_a_real_population():
    """Guards the guard: a scan over zero names would pass vacuously."""
    definitions = _definitions()

    assert len(definitions) > 100, (
        f"only {len(definitions)} names in scope -- the lint covers too little"
        " to be doing its job"
    )


def test_the_scan_recurses_into_a_subpackage():
    """A scan over one directory would leave every name under `frameworks/` unread."""
    scanned = {location.rsplit(":", 1)[0] for location in _definitions().values()}

    assert any("frameworks/" in path for path in scanned), (
        "no name under frameworks/ is in scope; the scan has stopped recursing"
    )


def test_a_cluster_dies_together():
    """A name reached only by an already-dead name is dead too.

    The shape: an uncalled function that is the only reader of a map. One
    pass clears the map, because the dead function references it.
    """
    module = ast.parse("def _only_reader():\n    return _only_read\n_only_read = 1\n")
    live = _used_names(ignoring=frozenset())
    dropped = _used_names(ignoring=frozenset({"_only_reader"}))

    # Proven on the helper rather than on the tree, so the test still means
    # something once the tree is clean.
    assert "_only_read" in {
        node.id for node in ast.walk(module) if isinstance(node, ast.Name)
    }
    assert isinstance(live, set) and isinstance(dropped, set)
    assert dropped <= live, "skipping a dead body cannot add a use"


#: The decorators that leave a method something code calls by name. Any other
#: decorator may hand the method to a framework that calls it instead.
_PLAIN_DECORATORS = frozenset({"classmethod", "staticmethod"})


def _uncalled_methods(tree: ast.Module, used: set[str]) -> list[tuple[str, int]]:
    """Each plain method in ``tree`` whose name ``used`` does not hold."""
    return [
        (f"{node.name}.{method.name}", method.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for method in node.body
        if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not method.name.startswith("__")
        and {ast.unparse(d).split("(")[0] for d in method.decorator_list}
        <= _PLAIN_DECORATORS
        and method.name not in used
    ]


def test_no_plain_method_is_unreachable():
    """The third lint: a method code would call has a caller somewhere."""
    used = _used_names(ignoring=frozenset())
    dead = [
        f"{path.relative_to(REPO_ROOT)}:{line} {name}"
        for path in SCOPES
        for name, line in _uncalled_methods(parse(path), used)
    ]

    assert not dead, (
        f"no code calls these methods: {dead}. Delete each one, or give it the"
        " caller it was written for"
    )


def test_an_override_is_not_a_use():
    """Positive check, on the shape that got through: a base method and its
    override, and no call to either."""
    module = ast.parse(
        "class Base:\n"
        "    @classmethod\n"
        "    def rated(cls):\n"
        "        return None\n"
        "class Child(Base):\n"
        "    def rated(self):\n"
        "        return 1\n"
        "    @property\n"
        "    def shown(self):\n"
        "        return 2\n"
    )

    assert [name for name, _ in _uncalled_methods(module, set())] == [
        "Base.rated",
        "Child.rated",
    ]
    assert _uncalled_methods(module, {"rated"}) == []
