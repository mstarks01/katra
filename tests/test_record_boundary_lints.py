"""The boundary of the stored record of a job (ADR 0179, section 4), and the
boundary of the scopes that a rule joins (ADR 0034).

A consumer reads the System Model and the assertion catalog through
:mod:`katra.graph_api`. The mypy plugin :mod:`tests.record_boundary_plugin`
refuses each read of a record outside its :data:`BOUNDARY`, and it holds the
tables. It also refuses code of a **Framework Package** that can combine the
facts of several scopes with no :func:`~katra.scopes.join_scopes`. This module
holds the import rule, the tests of the plugin, and the checks of each table.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import inspect
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import get_args, get_type_hints

import pytest
from mypy import api
from pydantic import BaseModel

from evals.harness.paths import REPO_ROOT
from katra import graph_api
from katra.assertions import AssertionRecord
from katra.system_model import SystemModel
from tests import record_boundary_plugin
from tests.record_boundary_plugin import (
    ADAPTER,
    ADAPTER_SITES,
    BOUNDARY,
    EACH_SCOPE_SITES,
    FACT,
    GRAPHS,
    HARNESS_MODULES,
    HARNESS_READERS,
    JOIN_SITES,
    RECORD_CLASSES,
    SCOPED_CLASSES,
    UNSCOPED_MEMBERS,
    WRITERS,
    lookups,
    outside_boundary,
)
from tests.source_tree import (
    DEFINITIONS,
    EXPERIMENTS,
    NOT_THE_SERVICE,
    PYTHON,
    imports,
    module_name,
    parse,
    source_file,
)
from tests.test_import_lints import _importers
from tests.test_rule_joins import JOINS

pytestmark = pytest.mark.lint

#: The modules that hold the record classes.
RECORD_MODULES = frozenset(name.rpartition(".")[0] for name in RECORD_CLASSES)

PLUGIN = Path(__file__).with_name("record_boundary_plugin.py")


def _record_class(target: str) -> bool:
    """Whether the dotted name ``target`` is a record class: a class whose MRO
    holds a class of :data:`RECORD_CLASSES`."""
    module, _, name = target.rpartition(".")
    value = getattr(importlib.import_module(module), name, None)
    return isinstance(value, type) and any(
        f"{held.__module__}.{held.__qualname__}" in RECORD_CLASSES
        for held in value.__mro__
    )


def record_imports(path: Path) -> list[str]:
    """Each record class and each record module that the file at ``path``
    binds by an import."""
    return sorted(
        target
        for target in imports(parse(path)).values()
        if target in RECORD_MODULES
        or (target.rpartition(".")[0] in RECORD_MODULES and _record_class(target))
    )


def test_only_a_module_of_the_boundary_imports_a_record_class() -> None:
    importers = {name for module in RECORD_MODULES for name in _importers(module, {})}
    found = {
        name: held
        for name in sorted(importers)
        if outside_boundary(module_name(REPO_ROOT / name))
        and (held := record_imports(REPO_ROOT / name))
    }

    assert not found, (
        "these modules import a record class or a record module outside the"
        f" boundary; read the typed graph through katra.graph_api: {found}"
    )


def test_the_import_rule_finds_each_spelling(tmp_path: Path) -> None:
    source = tmp_path / "reader.py"
    source.write_text(
        "from katra import assertions\n"
        "from katra.system_model import UNKNOWN, DataFlow as Flow, SystemModel\n"
    )

    assert record_imports(source) == [
        "katra.assertions",
        "katra.system_model.DataFlow",
        "katra.system_model.SystemModel",
    ]


#: The files of two modules of the table of the harness: the fixture gives a
#: read to the first one, and none to the second one.
_LISTED, _STALE = (
    path.relative_to(REPO_ROOT).as_posix()
    for path in sorted(filter(None, map(source_file, HARNESS_MODULES)))[:2]
)

#: The fixture tree of the plugin. A line that ends in ``# fault`` reads a
#: record, a line that ends in ``# scope`` can combine the facts of several
#: scopes, the module of ``# stale`` reads no record, and the run refuses no
#: other line.
_FIXTURE = {
    "src/katra/__init__.py": "",
    "src/katra/system_model.py": """\
class _Element:
    id: str = ""


class DataFlow(_Element):
    source: str = ""


class SystemModel:
    data_flows: list[DataFlow] = []

    def flow_count(self) -> int:
        return len(self.data_flows)
""",
    "src/katra/assertions.py": """\
class Assertion:
    predicate: str = ""


class AssertionCatalog:
    entries: list[Assertion] = []
    superseded: list[Assertion] = []
""",
    "src/katra/graph_api.py": """\
from typing import Protocol


class Observation:
    value: str = ""
    scope: tuple[str, ...] = ()
    scope_key: str = ""


class FactGroup:
    observations: tuple[Observation, ...] = ()


class SettledFacts:
    _observations: tuple[Observation, ...] = ()

    def by_value(self) -> dict[str, "SettledFacts"]:
        return {}

    def each_scope(self) -> tuple[Observation, ...]:
        return self._observations


class AcrossScopes:
    _observations: tuple[Observation, ...] = ()

    @property
    def settled(self) -> SettledFacts:
        return SettledFacts()


class SystemGraph(Protocol):
    def facts(self, predicate: str) -> AcrossScopes: ...
    def group(self, predicate: str) -> FactGroup: ...
    def observations(self) -> tuple[Observation, ...]: ...
    def relationships(self) -> tuple[str, ...]: ...
    def conflicts(self) -> tuple[str, ...]: ...
    def contradicted(self) -> frozenset[str]: ...
    def evidence(self) -> dict[str, str]: ...


class RecordGraph:
    def record_texts(self) -> str:
        return ""
""",
    "src/katra/scopes.py": """\
from katra.graph_api import Observation, SettledFacts


class ScopeJoin:
    supported: tuple[Observation, ...] = ()
    evidence: str | None = None


class ScopedStep:
    _facts: tuple[Observation, ...] = ()


def join_scopes(*steps: SettledFacts | ScopedStep) -> ScopeJoin:
    return ScopeJoin()
""",
    "src/katra/candidates.py": """\
from katra.graph_api import SettledFacts


def rows(facts: SettledFacts) -> int:
    return len(facts.each_scope())
""",
    "src/katra/frameworks/stride/rules.py": """\
from collections.abc import Iterator

from katra.graph_api import Observation, SettledFacts, SystemGraph
from katra.scopes import ScopedStep, join_scopes


def _stated_on_flow(graph: SystemGraph) -> list[str]:
    return [row.value for row in graph.facts("a").settled.each_scope()]


def _record_names_intermediary(graph: SystemGraph) -> object:
    login = graph.facts("a").settled.each_scope()  # scope
    token = graph.facts("b").settled.each_scope()  # scope
    return login and token


def _identifications(graph: SystemGraph) -> Iterator[SettledFacts]:
    yield graph.facts("a").settled


def _presents_a_credential(graph: SystemGraph) -> object:
    def joins(*identified: SettledFacts) -> object:
        for token, held in graph.facts("a").settled.by_value().items():
            yield join_scopes(*identified, held, graph.facts(token).settled).supported

    return [joins(each) for each in _identifications(graph)]


def _principal_absences(graph: SystemGraph) -> bool:
    login = graph.facts("a")  # scope
    token = graph.facts("b")  # scope
    return bool(login and token)


def _second_factor_stated_absent(graph: SystemGraph) -> object:
    held = graph.facts("a").settled
    step = ScopedStep()
    return held.each_scope(), step._facts, held._observations  # scope


def truth_values(graph: SystemGraph) -> bool:
    login = graph.facts("a")  # scope
    token = graph.facts("b")  # scope
    return bool(login and token)


def shared_keys(graph: SystemGraph) -> object:
    first = graph.facts("a").settled.by_value()  # scope
    return first.keys() & graph.facts("b").settled.by_value().keys()  # scope


def two_joins(graph: SystemGraph) -> bool:
    return all(join_scopes(each).evidence for each in _identifications(graph))  # scope


def same_scope(one: Observation, other: Observation) -> bool:
    if one.scope_key == other.scope_key:  # scope
        return True
    return one.scope == other.scope  # scope


def each_row(graph: SystemGraph) -> Iterator[object]:
    yield graph.observations()  # scope
    yield graph.relationships()  # scope
    yield graph.conflicts()  # scope
    yield graph.contradicted()  # scope
    yield graph.evidence()  # scope


def one_scope(graph: SystemGraph) -> list[str]:
    return [row.value for row in graph.group("a").observations]


STATED = _stated_on_flow
""",
    "src/katra/frameworks/stride/helper.py": """\
from katra.frameworks.stride.rules import _identifications
from katra.graph_api import SystemGraph


def _stated_on_flow(graph: SystemGraph) -> object:
    return [each for each in _identifications(graph)]  # scope
""",
    "src/katra/jobs.py": """\
from katra.system_model import SystemModel


class Checkpoint:
    system_model: SystemModel = SystemModel()

    def flows(self) -> int:
        count = lambda: len(self.system_model.data_flows)
        return count()

    def pair(self) -> tuple[SystemModel, int]:
        return self.system_model, self.flows()


def flows(checkpoint: Checkpoint) -> int:
    return checkpoint.system_model.flow_count()  # fault


FLOWS = Checkpoint().system_model.data_flows  # fault
""",
    "src/katra/early_questions.py": """\
from katra.graph_api import RecordGraph


def early_questions(graph: RecordGraph) -> str:
    return graph.record_texts()
""",
    "webapp/page.py": """\
from typing import TypedDict

from katra.early_questions import early_questions
from katra.graph_api import RecordGraph
from katra.jobs import Checkpoint


def hand_on(held: object) -> None:
    pass


def page(checkpoint: Checkpoint) -> None:
    hand_on(checkpoint.system_model)  # fault
    hand_on(checkpoint.system_model.data_flows[0].source)  # fault
    hand_on(checkpoint.flows())
    early_questions(RecordGraph())


def drawn(graph: RecordGraph) -> str:
    def nested() -> str:
        return graph.record_texts()

    return nested()


drawn(RecordGraph())  # fault


class Row(TypedDict, total=False):
    ctx: dict[str, int]


def held(row: Row) -> int | None:
    return row.get("ctx", {}).get("error")
""",
    "webapp/made.py": """\
from enum import Enum
from functools import partial
from typing import Literal, assert_type

from katra.assertions import AssertionCatalog
from katra.jobs import Checkpoint
from katra.system_model import SystemModel


class Colour(Enum):
    RED = 1


def add(first: int, second: int) -> int:
    return first + second


def counted(model: SystemModel) -> int:
    return model.flow_count()  # fault


def made() -> object:
    return SystemModel()  # fault


def paired(checkpoint: Checkpoint) -> object:
    return checkpoint.pair()  # fault


def superseded(catalog: AssertionCatalog) -> int:
    return len(catalog.superseded)  # fault


assert_type(Colour.RED.value, Literal[1])
partial(add, 1)("x")  # type: ignore[arg-type]
""",
    "evals/__init__.py": """\
from katra.jobs import Checkpoint

FLOWS = Checkpoint().system_model.data_flows  # fault
""",
    "evals/harness/unlisted.py": """\
from katra.jobs import Checkpoint

FLOWS = Checkpoint().system_model.data_flows  # fault
""",
    _LISTED: """\
from katra.jobs import Checkpoint

FLOWS = Checkpoint().system_model.data_flows
""",
    _STALE: """\
from katra.jobs import Checkpoint  # stale

COUNT = Checkpoint().flows()
""",
    "examples/walkthrough.py": """\
from katra.jobs import Checkpoint

FLOWS = Checkpoint().system_model.data_flows
""",
}


def _run(root: Path) -> set[str]:
    """Each line of the fixture tree at ``root`` that the mypy run refuses, as
    ``path:line [code]``."""
    root.joinpath("mypy.ini").write_text(
        f"[mypy]\nplugins = {PLUGIN}\nexplicit_package_bases = True\n"
        "warn_unused_ignores = True\n"
        "mypy_path = $MYPY_CONFIG_FILE_DIR/src:$MYPY_CONFIG_FILE_DIR\n"
    )
    out, _, _ = api.run(
        ["--config-file", str(root / "mypy.ini"), "--cache-dir", str(root / "cache")]
        + [str(root / name) for name in _FIXTURE if name.endswith(".py")]
    )
    return {
        f"{line.split(': error:')[0].removeprefix(f'{root}/')} [{code}"
        for line in out.splitlines()
        if ": error:" in line
        for code in [line.rpartition(" [")[2]]
    }


@pytest.fixture(scope="module")
def fixture_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("record_boundary")
    for name, text in _FIXTURE.items():
        root.joinpath(name).parent.mkdir(parents=True, exist_ok=True)
        root.joinpath(name).write_text(text)
    return root


#: The code of the error that the run gives on a line with each mark.
_MARKS = {
    "# fault": "record-boundary",
    "# scope": "scope-boundary",
    "# stale": "unused-ignore",
}


def _faults() -> set[str]:
    return {
        f"{name}:{number} [{code}]"
        for name, text in _FIXTURE.items()
        for number, line in enumerate(text.splitlines(), start=1)
        for mark, code in _MARKS.items()
        if line.endswith(mark)
    }


def test_the_plugin_refuses_exactly_the_faults(fixture_tree: Path) -> None:
    """A read, also of the superseded rows of a catalog, a method call, a class
    call that gives a record, a record that a call hands on, also in a tuple, a
    read outside the definitions of a writer, and a call of a consumer whose
    signature names the adapter fail. A read in a module under ``evals/`` that
    the table of the harness does not name fails, and so does a module of the
    table that reads no record. A read inside a definition of a writer,
    a lambda in it, an adapter site, and a module outside the scope pass. The
    run gives no other error, so each hook keeps the type that mypy's own
    plugin infers: the ``get`` of a ``TypedDict``, the ``value`` of an
    ``Enum`` member, and a call of a ``partial``.

    In a **Framework Package**, these fail: a read of the scope of a fact, the
    facts of every scope from another member of the graph, a private name of a
    step, ``each_scope`` outside its table, the truth values and the shared keys
    of two lookups, the evidence of two joins, and a listed site with one lookup
    more than its table gives. A listed join, a site of ``each_scope`` with one
    lookup, the rows of one scope, and a module outside the packages pass."""
    assert _run(fixture_tree) == _faults()


def test_the_plugin_refuses_the_faults_on_a_warm_cache(fixture_tree: Path) -> None:
    _run(fixture_tree)

    assert _run(fixture_tree) == _faults()


def test_the_plugin_refuses_the_faults_after_a_change_of_an_import(
    fixture_tree: Path,
) -> None:
    """mypy checks a cached module again when a module that it reads changes,
    and it does not compute the dependencies of that module again."""
    _run(fixture_tree)
    with fixture_tree.joinpath("src/katra/jobs.py").open("a") as jobs:
        jobs.write("\n\nADDED = 1\n")

    assert _run(fixture_tree) == _faults()


def test_each_run_of_mypy_loads_the_plugin() -> None:
    """``uv run mypy`` in CI, in the pre-push hook and in a worktree reads
    ``[tool.mypy]`` of ``pyproject.toml``, which names the plugin by its path
    from the root."""
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert config["tool"]["mypy"]["plugins"] == [
        PLUGIN.relative_to(REPO_ROOT).as_posix()
    ]


def test_the_plugin_holds_the_roots_of_the_service():
    """mypy loads the plugin by its path, so it cannot import
    :data:`~tests.source_tree.NOT_THE_SERVICE`. Its
    :data:`~tests.record_boundary_plugin.SERVICE` names a folder under each root
    of the service, and under no other root."""
    roots = {Path(folder).parts[0] for folder in record_boundary_plugin.SERVICE}

    assert roots == set(PYTHON) - NOT_THE_SERVICE.keys()


def _top_level(module: str) -> dict[str, ast.stmt]:
    path = source_file(module)
    assert path is not None, module
    return {
        node.name: node for node in parse(path).body if isinstance(node, DEFINITIONS)
    }


def test_each_table_names_real_modules_and_definitions() -> None:
    absent = [
        f"{module}.{name}"
        for module, names in WRITERS.items()
        for name in names
        if name not in _top_level(module)
    ]
    adapter_module, _, adapter = ADAPTER.rpartition(".")

    assert WRITERS.keys() <= BOUNDARY and not absent, absent
    assert all(importlib.util.find_spec(module) for module in BOUNDARY)
    assert all(_record_class(name) for name in RECORD_CLASSES)
    assert adapter in _top_level(adapter_module)
    assert record_boundary_plugin.DEFINITIONS == DEFINITIONS


def test_the_scope_rules_name_real_classes_and_members() -> None:
    """The plugin compares names, and its fixture tree has classes of its own,
    so only this test sees a new name in the service."""
    absent = [
        name
        for name in (*SCOPED_CLASSES, *GRAPHS, FACT)
        if name.rpartition(".")[2] not in _top_level(name.rpartition(".")[0])
    ]

    assert not absent
    assert {"facts", *UNSCOPED_MEMBERS} <= set(dir(graph_api.SystemGraph))
    assert {"scope", "scope_key"} <= get_type_hints(graph_api.Observation).keys()
    assert "each_scope" in dir(graph_api.SettledFacts)


def test_each_scope_site_holds_the_lookups_of_its_table() -> None:
    """``mypy`` compares the counts at each lookup, so it does not see an entry
    whose definition has none or does not exist."""
    allowed = {**JOIN_SITES, **dict.fromkeys(EACH_SCOPE_SITES, 1)}
    found = {}
    for site in allowed:
        module, _, name = site.rpartition(".")
        found[site] = lookups(_top_level(module)[name])

    assert found == allowed
    assert not JOIN_SITES.keys() & EACH_SCOPE_SITES.keys()
    assert all(EACH_SCOPE_SITES.values())


def test_each_join_has_its_chains_in_the_table() -> None:
    """Each site calls ``join_scopes`` at most once, and ``JOINS`` holds the
    chains of each call, so a new join fails until it has a row."""
    calls: Counter[str] = Counter()
    for site in JOIN_SITES:
        module, _, name = site.rpartition(".")
        calls[site] = sum(
            "join_scopes" in (getattr(node, "id", None), getattr(node, "attr", None))
            for node in ast.walk(_top_level(module)[name])
        )

    assert +calls == Counter(JOINS.keys())


#: The model classes that a field of a record holds, at each depth, and that
#: are not record classes: the rule does not refuse a read of one. A change of
#: ``RECORD_CLASSES`` needs a ruling of the maintainer.
PARTS = frozenset(
    {
        "katra.assertions.CatalogIssue",
        "katra.assertions.ProjectionOutcome",
        "katra.assertions.Qualifier",
        "katra.assertions.Quarantined",
        "katra.assertions.SpanSection",
        "katra.assertions.Subject",
        "katra.assertions.SupportSpan",
        "katra.system_model.AnsweredAttribute",
        "katra.system_model.Citation",
        "katra.system_model.DroppedCitation",
        "katra.system_model.DroppedStub",
        "katra.system_model.ElementControl",
        "katra.system_model.ExcerptRepair",
        "katra.system_model.ExtractedValue",
        "katra.system_model.StrippedStub",
    }
)


def _parts(hint: object) -> Iterator[object]:
    yield hint
    for member in get_args(hint):
        yield from _parts(member)


def _model_classes() -> set[str]:
    """Each model class of the System Model and of the assertion record, and
    each model class that a field of one holds, at each depth. The type hints
    resolve each forward reference."""
    found: set[type[BaseModel]] = set()
    todo: list[type[BaseModel]] = [SystemModel, AssertionRecord]
    while todo:
        held = todo.pop()
        if held not in found:
            found.add(held)
            todo += [
                part
                for hint in get_type_hints(held).values()
                for part in _parts(hint)
                if isinstance(part, type) and issubclass(part, BaseModel)
            ]
    return {f"{held.__module__}.{held.__qualname__}" for held in found}


def test_each_model_class_of_a_record_is_a_record_class_or_a_part() -> None:
    """A new field that holds a new model class fails until the class is a
    record class or a part."""
    classes = _model_classes()
    records = {name for name in classes if _record_class(name)}

    assert classes - records == PARTS


def test_each_module_of_the_harness_table_is_in_one_group_and_mypy_checks_it() -> None:
    """The ``mypy`` run refuses an entry whose module reads no record. It does
    not see an entry with no file, or one under the experiments, which
    ``pyproject.toml`` excludes."""
    unchecked = [
        module
        for module in HARNESS_MODULES
        if (path := source_file(module)) is None
        or path.is_relative_to(REPO_ROOT / EXPERIMENTS)
    ]

    assert not unchecked
    assert sum(map(len, HARNESS_READERS.values())) == len(HARNESS_MODULES)


def test_each_adapter_site_names_the_adapter_in_its_signature() -> None:
    adapter = ADAPTER.rpartition(".")[2]
    sites = {
        site: inspect.signature(
            getattr(
                importlib.import_module(site.rpartition(".")[0]),
                site.rpartition(".")[2],
            )
        )
        for site in ADAPTER_SITES
    }

    assert all(ADAPTER_SITES.values())
    assert all(adapter in str(signature) for signature in sites.values()), sites
