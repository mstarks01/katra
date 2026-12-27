"""The boundary of the stored record of a job (ADR 0179, section 4, as ADR
0184 amends it).

A consumer reads the System Model and the assertion catalog through
:mod:`katra.graph_api`. Only a module of :data:`BOUNDARY` reads the two
records directly. A **Carrier** of :data:`CARRIERS` takes them and only
hands them on to a module of the boundary (ADR 0184, section 5). Each other
module of ``src/katra`` that reads them is in :data:`MIGRATING`. The list holds
only a module that :data:`HELD_ON_MIGRATING` names with its reason, it can
only become shorter, and an entry that reads no record fails. The boundary
changes only by an ADR that amends ADR 0179.

A module **reads the records** where it imports a name from a record module
that is not vocabulary and not a schema name, or where it reads an attribute
of :data:`RECORD_ATTRIBUTES`. Vocabulary is a closed set or a sentinel (a
``Literal`` type, a text constant, or a tuple or a frozenset of text). A
schema name is a name of :data:`SCHEMA_NAMES`. The attribute rule reads the
name only, so a read of the same name on another object counts too, except
each read of :data:`OTHER_OBJECTS`. An import from the package root
``katra`` of a record module counts as a read.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
from collections import Counter
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Any, Literal, TypeVar, get_args, get_origin, get_type_hints

import pytest
from pydantic import BaseModel

from katra.assertions import AssertionCatalog, AssertionRecord
from katra.system_model import ELEMENT_CLASSES, SystemModel
from tests.source_tree import (
    PYTHON,
    declared_subset,
    imports,
    module_name,
    parse,
    source_files,
)

pytestmark = pytest.mark.lint

#: The modules that hold the two record types.
RECORD_MODULES = frozenset({"katra.system_model", "katra.assertions"})

#: The attributes that only the System Model or the assertion catalog holds:
#: the element groups and the readers of a model, the attributes of an element
#: that a projection or the gate reads, and the parts of a catalog.
RECORD_ATTRIBUTES = frozenset(
    {
        "external_entities",
        "processes",
        "data_stores",
        "data_flows",
        "trust_boundaries",
        "assumptions",
        "capabilities",
        "elements",
        "zoned_elements",
        "boundary_crossings",
        "trust_zone",
        "authentication",
        "encryption_in_transit",
        "encryption_at_rest",
        "data_classification",
        "exposure",
        "protocol",
        "technology",
        "interface_kind",
        "entries",
        "subjects",
        "registry_version",
    }
)

#: The modules that read the records by design (ADR 0179, section 4, and ADR
#: 0184): the record modules, the validity gate, the writers, the stores, the
#: readers that the adapter calls, and the adapter.
BOUNDARY = frozenset(
    {
        "katra.analysis",
        "katra.answer_state",
        "katra.assertions",
        "katra.capability_reader",
        "katra.diagram_model",
        "katra.evidence",
        "katra.extraction_gate",
        "katra.fact_writes",
        "katra.field_capabilities",
        "katra.graph",
        "katra.graph_api",
        "katra.jobs",
        "katra.links",
        "katra.merge",
        "katra.pipeline",
        "katra.protocol_defaults",
        "katra.readings",
        "katra.report",
        "katra.system_model",
        "katra.tag_classification",
        "katra.validation",
    }
)

#: The modules of :data:`BOUNDARY` that only write the record or store it
#: (ADR 0184), each with the functions or the class that do it.
WRITERS_AND_STORES: dict[str, tuple[str, ...]] = {
    "katra.answer_state": ("QuestionSet",),
    "katra.capability_reader": ("with_stated_capabilities",),
    "katra.jobs": ("Checkpoint",),
    "katra.links": ("apply_answers",),
    "katra.pipeline": ("_paused", "_seeded_state", "answered_state"),
    "katra.protocol_defaults": ("with_protocol_defaults",),
    "katra.report": ("Report",),
    "katra.tag_classification": ("with_tag_classification",),
}

#: The names of a whole record. A function whose return annotation names one
#: writes the record, or gives back the record that its object stores.
WHOLE_RECORDS = frozenset({"AssertionCatalog", "AssertionRecord", "SystemModel"})

#: The schema names: the names of a record module that are not a read (ADR
#: 0184). A schema name takes no record of a job as an argument and returns
#: none.
SCHEMA_NAMES: dict[str, frozenset[str]] = {
    "katra.assertions": frozenset(
        {
            "CROSS_CONFLICTS",
            "EXTRACTED",
            "OwnerQuestion",
            "PROJECTION_VERSION",
            "Predicate",
            "REGISTRY",
            "SUBJECT_PREFIXES",
            "parse_predicate",
            "projected_attribute",
            "projection_fields",
            "read_assertion_id",
            "referent_type",
            "writes_an_answer",
        }
    ),
    "katra.system_model": frozenset(
        {
            "ATTRIBUTE_NAME_MAX_CHARS",
            "CONTROL_VALUE_MAX_CHARS",
            "ELEMENT_CLASS_NAMES",
            "ELEMENT_ID_MAX_CHARS",
            "ELEMENT_TYPE_NOUNS",
            "EXCERPT_MAX_CHARS",
            "FlowIdError",
            "PLAIN_ID_RE",
            "all_attribute_names",
            "assumable_attribute_names",
            "attribute_max_chars",
            "attribute_terms",
            "element_prefix",
            "flow_id_version",
            "id_prefix",
            "is_zone",
            "make_element_id",
            "make_flow_id",
            "mentioned_ids",
            "parse_flow_id",
            "type_attribute_names",
        }
    ),
}

#: Each read of an attribute of :data:`RECORD_ATTRIBUTES` that reads another
#: object, by module and attribute, with the object. The lint does not count
#: one read of each entry.
OTHER_OBJECTS: dict[tuple[str, str], str] = {
    ("katra.prompts", ".subjects"): (
        "render_predicates reads Predicate.subjects, the subject types of a"
        " registry row"
    ),
    ("katra.reading_origins", ".elements"): (
        "_items reads TypedDfd.elements, the elements of a reading"
    ),
    ("katra.reading_origins", ".trust_boundaries"): (
        "_items reads TypedDfd.trust_boundaries, the trust boundaries of a reading"
    ),
    ("katra.reading_origins", ".data_flows"): (
        "_items reads TypedDfd.data_flows, the data flows of a reading"
    ),
    ("katra.report_marks", ".elements"): (
        "analyst_added reads TypedDfd.elements, the elements of a confirmed reading"
    ),
    ("katra.report_marks", ".trust_boundaries"): (
        "analyst_added reads TypedDfd.trust_boundaries, the trust boundaries of"
        " a confirmed reading"
    ),
    ("katra.report_marks", ".data_flows"): (
        "analyst_added reads TypedDfd.data_flows, the data flows of a confirmed reading"
    ),
}

#: The modules outside the boundary that read the records and are not
#: carriers. Each one is in :data:`HELD_ON_MIGRATING`, and the list can only
#: become shorter (ADR 0179, section 4).
MIGRATING = frozenset({"katra.answer_effects"})

#: Each module of :data:`MIGRATING`, with the reason that the typed graph API
#: does not serve it.
HELD_ON_MIGRATING: dict[str, str] = {
    "katra.answer_effects": (
        "capability_effects writes one statement onto a copy of the model and"
        " reads the copy; the typed graph API gives no read of a supposed"
        " answer before a consumer needs one"
    ),
}

#: The carriers (ADR 0184, section 5): the modules outside the boundary that
#: receive the record of a job and only hand it on to a module of
#: :data:`BOUNDARY` or to a function of their own.
CARRIERS = frozenset({"katra.early_questions", "katra.job_controls"})


#: The parts of :data:`~tests.source_tree.PYTHON` that are not the service.
NOT_THE_SERVICE: dict[str, str] = dict.fromkeys(
    ("webapp", "evals", "examples", ".github/scripts", "src/image_cuts.py"),
    "ADR 0179 draws the boundary around the modules of the service, and this"
    " code is not a module of katra",
)


def _service_files() -> list[Path]:
    """Each module of ``src/katra``."""
    return declared_subset(source_files(*PYTHON), NOT_THE_SERVICE)


def _closed_set(module: str, name: str) -> bool:
    """Whether ``name`` of the record module ``module`` is a closed set or a
    sentinel."""
    value = getattr(importlib.import_module(module), name)
    if get_origin(value) is Literal or isinstance(value, str):
        return True
    return isinstance(value, tuple | frozenset) and all(
        isinstance(member, str) for member in value
    )


def _not_a_read(module: str, name: str) -> bool:
    """Whether ``name`` of the record module ``module`` is vocabulary or a
    schema name, and so not a read."""
    return name in SCHEMA_NAMES.get(module, frozenset()) or _closed_set(module, name)


def _reads(path: Path) -> Counter[str]:
    """Each read of the records in ``path``, before :data:`OTHER_OBJECTS`."""
    reads: Counter[str] = Counter()
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.ImportFrom) and node.module == "katra":
            reads.update(
                f"import {alias.name}"
                for alias in node.names
                if f"katra.{alias.name}" in RECORD_MODULES
            )
        elif isinstance(node, ast.ImportFrom) and node.module in RECORD_MODULES:
            reads.update(
                f"import {alias.name}"
                for alias in node.names
                if not _not_a_read(node.module, alias.name)
            )
        elif isinstance(node, ast.Import):
            reads.update(
                f"import {alias.name}"
                for alias in node.names
                if alias.name in RECORD_MODULES
            )
        elif isinstance(node, ast.Attribute) and node.attr in RECORD_ATTRIBUTES:
            reads[f".{node.attr}"] += 1
    return reads


@cache
def record_reads() -> dict[str, Counter[str]]:
    """Each module of ``src/katra`` that reads the records, with its reads."""
    found: dict[str, Counter[str]] = {}
    for path in _service_files():
        module = module_name(path)
        other = Counter(read for held, read in OTHER_OBJECTS if held == module)
        reads = _reads(path) - other
        if reads:
            found[module] = reads
    return found


def test_no_module_outside_the_boundary_reads_the_records() -> None:
    outside = sorted(set(record_reads()) - BOUNDARY - MIGRATING - CARRIERS)

    assert not outside, (
        "these modules read the System Model or the assertion catalog directly;"
        f" read the typed graph through katra.graph_api: {outside}"
    )


def test_each_listed_module_reads_the_records() -> None:
    moved = sorted((MIGRATING | CARRIERS) - set(record_reads()))

    assert not moved, (
        "these modules take no record; remove them from MIGRATING or from"
        f" CARRIERS: {moved}"
    )


def test_the_list_of_modules_that_migrate_does_not_grow() -> None:
    """The list holds 1 module. ADR 0179 rules that the list only becomes
    shorter, so a change that moves a module lowers this number."""
    assert len(MIGRATING) == 1


def test_the_list_of_carriers_holds_its_modules() -> None:
    """The list holds 2 modules. A change of the list changes this number."""
    assert len(CARRIERS) == 2


def test_the_boundary_and_the_lists_name_modules_apart() -> None:
    held = {module_name(path) for path in _service_files()}
    lists = (BOUNDARY, MIGRATING, CARRIERS)

    assert all(listed <= held for listed in lists)
    assert sum(map(len, lists)) == len(BOUNDARY | MIGRATING | CARRIERS)


def test_each_module_on_the_list_is_held_with_its_reason() -> None:
    """The list holds only a module that :data:`HELD_ON_MIGRATING` names, and
    each one has a reason."""
    assert HELD_ON_MIGRATING.keys() == MIGRATING
    assert all(HELD_ON_MIGRATING.values())


def test_each_record_attribute_is_an_attribute_of_a_record() -> None:
    record_classes = (SystemModel, AssertionCatalog, *ELEMENT_CLASSES.values())
    held = {name for cls in record_classes for name in dir(cls)} | {
        name for cls in record_classes for name in cls.model_fields
    }

    assert RECORD_ATTRIBUTES <= held, sorted(RECORD_ATTRIBUTES - held)


def test_a_closed_set_and_a_schema_name_are_not_a_read_and_a_reader_is() -> None:
    assert _not_a_read("katra.assertions", "PredicateName")
    assert _not_a_read("katra.system_model", "UNKNOWN")
    assert _not_a_read("katra.assertions", "GRAPH_BOUND")
    assert _not_a_read("katra.assertions", "REGISTRY")
    assert not _not_a_read("katra.system_model", "attribute_names")
    assert not _not_a_read("katra.assertions", "settled")


def test_each_read_of_another_object_is_in_its_module() -> None:
    """Each entry of :data:`OTHER_OBJECTS` names a read that its module makes."""
    raw = {module_name(path): _reads(path) for path in _service_files()}
    absent = [
        (module, read)
        for module, read in OTHER_OBJECTS
        if not raw.get(module, Counter())[read]
    ]

    assert not absent, absent


def test_each_schema_name_is_in_its_record_module() -> None:
    absent = [
        f"{module}.{name}"
        for module, names in SCHEMA_NAMES.items()
        for name in sorted(names)
        if not hasattr(importlib.import_module(module), name)
    ]

    assert SCHEMA_NAMES.keys() <= RECORD_MODULES and not absent, absent


def _hint_parts(hint: object) -> Iterator[object]:
    """The type hint ``hint`` and each part of it, at each depth."""
    yield hint
    members = hint if isinstance(hint, list) else get_args(hint)
    for member in members:
        yield from _hint_parts(member)


def _classes(hint: object) -> Iterator[type]:
    """Each class that the type hint ``hint`` names, at each depth."""
    return (part for part in _hint_parts(hint) if isinstance(part, type))


@cache
def _record_types() -> tuple[type, ...]:
    """Each model class of a record of a job: the System Model, the assertion
    record, and each model class that a field of one of them holds, at each
    depth."""
    found: set[type] = set()
    todo: list[type[BaseModel]] = [SystemModel, AssertionRecord]
    while todo:
        record = todo.pop()
        if record not in found:
            found.add(record)
            todo += [
                held
                for field in record.model_fields.values()
                for held in _classes(field.annotation)
                if issubclass(held, BaseModel)
            ]
    return tuple(found)


#: The annotations that can hold a record and name no record type.
_ANNOTATIONS_THAT_CAN_HOLD_A_RECORD: tuple[object, ...] = (Any, object, BaseModel)


def _can_hold_a_record_without_its_name(hint: object) -> bool:
    """Whether a part of the type hint ``hint``, at each depth, is ``Any``,
    ``object``, ``BaseModel`` or a type variable."""
    return any(
        isinstance(part, TypeVar)
        or any(part is held for held in _ANNOTATIONS_THAT_CAN_HOLD_A_RECORD)
        for part in _hint_parts(hint)
    )


def _can_hold_a_record(hints: Mapping[str, object]) -> bool:
    return any(
        _can_hold_a_record_without_its_name(hint)
        or any(issubclass(held, _record_types()) for held in _classes(hint))
        for hint in hints.values()
    )


def _takes_or_returns_a_record(value: object) -> bool:
    """Whether ``value`` takes a record of a job as an argument or returns one.

    A callable does where the annotation of a parameter or of its return names
    a record type or can hold a record without its name
    (:func:`_can_hold_a_record_without_its_name`), where a parameter or its
    return has no annotation, or where its signature cannot be read. It reads
    the function inside a wrapper. A class does where it is a record type, or
    where the annotation of a field names one or can hold a record without its
    name. A dataclass instance or a model instance does where its class does.
    Another constant does where it is a record, or where a member of it, at
    each depth, takes or returns one.
    """
    if isinstance(value, type):
        return issubclass(value, _record_types()) or _can_hold_a_record(
            get_type_hints(value)
        )
    if dataclasses.is_dataclass(value) or isinstance(value, BaseModel):
        return _takes_or_returns_a_record(type(value))
    if callable(value):
        function = inspect.unwrap(value)
        try:
            hints = get_type_hints(function)
            parameters = inspect.signature(function).parameters
        except (TypeError, ValueError):
            return True
        return bool({*parameters, "return"} - hints.keys()) or _can_hold_a_record(hints)
    if isinstance(value, Mapping):
        members = [*value.keys(), *value.values()]
    elif isinstance(value, tuple | list | set | frozenset):
        members = list(value)
    else:
        return isinstance(value, _record_types())
    return any(_takes_or_returns_a_record(member) for member in members)


def test_no_schema_name_takes_or_returns_a_record() -> None:
    """A name is a schema name only where it takes no record of a job as an
    argument and returns none (ADR 0184)."""
    reads = [
        f"{module}.{name}"
        for module, names in SCHEMA_NAMES.items()
        for name in sorted(names)
        if _takes_or_returns_a_record(getattr(importlib.import_module(module), name))
    ]

    assert not reads, reads


def test_the_rule_refuses_a_reader_of_a_record() -> None:
    model = importlib.import_module("katra.system_model")

    assert _takes_or_returns_a_record(model.attribute_names)
    assert _takes_or_returns_a_record(model.normalize_element_ids)
    assert _takes_or_returns_a_record(model.Assumption)
    assert _takes_or_returns_a_record((SystemModel(),))
    assert _takes_or_returns_a_record(lambda value: value)
    assert _takes_or_returns_a_record(cache(model.attribute_names))
    assert not _takes_or_returns_a_record(model.make_element_id)


class _Box(BaseModel):
    """A model that is not a record and holds one."""

    model: SystemModel


_Held = TypeVar("_Held")


def _takes_any(value: Any) -> str:
    return str(value)


def _takes_an_object(value: object) -> str:
    return str(value)


def _takes_a_model(value: BaseModel) -> str:
    return str(value)


def _takes_a_type_variable(value: _Held) -> _Held:
    return value


def test_a_model_instance_is_read_by_its_class() -> None:
    assert _takes_or_returns_a_record(_Box(model=SystemModel()))


def test_an_annotation_that_can_hold_a_record_fails_the_rule() -> None:
    """An annotation that can hold a record without its name fails."""
    assert _takes_or_returns_a_record(_takes_any)
    assert _takes_or_returns_a_record(_takes_an_object)
    assert _takes_or_returns_a_record(_takes_a_model)
    assert _takes_or_returns_a_record(_takes_a_type_variable)


def _annotation(node: ast.AST) -> ast.expr | None:
    """The annotation that ``node`` holds itself, or ``None``."""
    if isinstance(node, ast.AnnAssign | ast.arg):
        return node.annotation
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return node.returns
    return None


def _record_names(tree: ast.Module) -> set[str]:
    """Each local name that ``tree`` imports with ``from`` from a record module
    and that is neither vocabulary nor a schema name."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in RECORD_MODULES
        for alias in node.names
        if not _not_a_read(node.module, alias.name)
    }


def _returns_a_whole_record(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.returns is not None
        and any(
            isinstance(name, ast.Name) and name.id in WHOLE_RECORDS
            for name in ast.walk(node.returns)
        )
    )


def _unheld_reads(path: Path) -> list[str]:
    """Each use of a record in ``path`` that neither writes the record nor
    stores it.

    A use is each occurrence of a name that the module imports with ``from``
    from a record module and that is not vocabulary and not a schema name, or
    of an attribute of :data:`RECORD_ATTRIBUTES`. A use is held where it sits
    in a type annotation, or in the body of a function whose return annotation
    names a name of :data:`WHOLE_RECORDS`.
    """
    tree = parse(path)
    names = _record_names(tree)
    parts = [
        node if _returns_a_whole_record(node) else _annotation(node)
        for node in ast.walk(tree)
    ]
    held = {id(inner) for part in parts if part for inner in ast.walk(part)}
    uses = [
        (node, node.id if isinstance(node, ast.Name) else node.attr)
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.Attribute) and id(node) not in held
    ]
    return [
        f"line {node.lineno}: {name}"
        for node, name in uses
        if name in (names if isinstance(node, ast.Name) else RECORD_ATTRIBUTES)
    ]


def _module_path(module: str) -> Path:
    return next(path for path in _service_files() if module_name(path) == module)


def test_each_writer_and_store_only_writes_the_record_or_stores_it() -> None:
    """ADR 0184: each use of a record in a module of
    :data:`WRITERS_AND_STORES` sits in a type annotation or in a function that
    returns a whole record."""
    found = {
        module: reads
        for module in WRITERS_AND_STORES
        if (reads := _unheld_reads(_module_path(module)))
    }

    assert not found, found


def test_each_writer_and_store_names_its_site() -> None:
    absent = [
        f"{module}.{site}"
        for module, sites in WRITERS_AND_STORES.items()
        for site in sites
        if not hasattr(importlib.import_module(module), site)
    ]

    assert WRITERS_AND_STORES.keys() <= BOUNDARY and not absent, absent


def test_a_reader_in_a_module_is_not_held(tmp_path: Path) -> None:
    source = tmp_path / "reader.py"
    source.write_text(
        "from katra.system_model import SystemModel\n"
        "def written(model: SystemModel) -> SystemModel:\n"
        "    return model.model_copy(update={'assumptions': model.assumptions})\n"
        "def count(model: SystemModel) -> int:\n"
        "    return len(model.data_flows)\n"
    )

    assert _unheld_reads(source) == ["line 5: data_flows"]


def _in_boundary(target: str) -> bool:
    """Whether the dotted name ``target`` is a module of :data:`BOUNDARY` or a
    name in one."""
    return any(
        target == module or target.startswith(f"{module}.") for module in BOUNDARY
    )


def _callee_root(call: ast.Call) -> ast.Name | None:
    """The name that the function of ``call`` starts from, such as
    ``RecordGraph`` in ``RecordGraph.of_extracted(...)``."""
    function = call.func
    while isinstance(function, ast.Attribute):
        function = function.value
    return function if isinstance(function, ast.Name) else None


def _record_values(
    function: ast.FunctionDef | ast.AsyncFunctionDef, names: set[str]
) -> set[str]:
    """Each parameter of ``function`` and each annotated local name in its body
    whose annotation names a name of ``names``."""
    arguments = function.args
    bound = [
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *filter(None, (arguments.vararg, arguments.kwarg)),
    ]
    held = [(arg.arg, arg.annotation) for arg in bound]
    held += [
        (node.target.id, node.annotation)
        for node in ast.walk(function)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    ]
    return {
        name
        for name, annotation in held
        if annotation is not None and _annotation_names(annotation) & names
    }


def _annotation_names(annotation: ast.expr) -> set[str]:
    """Each name that ``annotation`` holds, at each depth, also in a string
    annotation. A string that is no expression, such as a value of
    ``Annotated``, names nothing."""
    found = {part.id for part in ast.walk(annotation) if isinstance(part, ast.Name)}
    for part in ast.walk(annotation):
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            try:
                quoted = ast.parse(part.value, mode="eval").body
            except SyntaxError:
                continue
            found |= _annotation_names(quoted)
    return found


def _whole_record_imports(tree: ast.Module) -> set[str]:
    """Each import in ``tree`` of a record module whole, and each read of a
    record module as an attribute of the package root ``katra``, by its line."""
    roots = {name for name, target in imports(tree).items() if target == "katra"}
    found = {
        f"line {node.lineno}: import katra.{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in roots
        and f"katra.{node.attr}" in RECORD_MODULES
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            held = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module == "katra":
            held = [f"katra.{alias.name}" for alias in node.names]
        else:
            continue
        found |= {
            f"line {node.lineno}: import {module}"
            for module in held
            if module in RECORD_MODULES
        }
    return found


def _carrier_faults(path: Path) -> list[str]:
    """Each use of a record in ``path`` that a carrier cannot make (ADR 0184,
    section 5).

    A carrier names a name of :func:`_record_names` only in an import or in a
    type annotation, and it imports no record module whole. A **record value**
    is a parameter or an annotated local name whose annotation names one, also
    in a string annotation. A carrier uses a record value only as an
    argument, by position or by keyword, of a call whose function is a name
    that the module imports from a module of :data:`BOUNDARY`, an attribute of
    such a name, or a function at the top level of the module. Each other use
    of a record value fails: an attribute, a method call, a comparison, a
    return, a store, or an argument to another function. A class field whose
    annotation names a record name fails, and a read of an attribute of
    :data:`RECORD_ATTRIBUTES` fails.
    """
    tree = parse(path)
    names = _record_names(tree)
    bound = imports(tree)
    own = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    annotated = {
        id(inner)
        for node in ast.walk(tree)
        if (part := _annotation(node)) is not None
        for inner in ast.walk(part)
    }
    handed: set[int] = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or (root := _callee_root(call)) is None:
            continue
        if (root.id in own and call.func is root) or _in_boundary(
            bound.get(root.id, "")
        ):
            handed |= {
                id(arg) for arg in (*call.args, *(k.value for k in call.keywords))
            }
    faults = {
        f"line {node.lineno}: {name}"
        for node in ast.walk(tree)
        for name in (
            node.attr if isinstance(node, ast.Attribute) else None,
            node.id if isinstance(node, ast.Name) else None,
        )
        if (name in RECORD_ATTRIBUTES and isinstance(node, ast.Attribute))
        or (name in names and isinstance(node, ast.Name) and id(node) not in annotated)
    }
    faults |= {
        f"line {node.lineno}: field {node.target.id}"
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for node in cls.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and _annotation_names(node.annotation) & names
    }
    faults |= _whole_record_imports(tree)
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        values = _record_values(function, names)
        faults |= {
            f"line {node.lineno}: value {node.id}"
            for node in ast.walk(function)
            if isinstance(node, ast.Name)
            and node.id in values
            and id(node) not in handed
        }
    return sorted(faults)


def test_each_carrier_only_hands_the_record_on() -> None:
    """ADR 0184, section 5: a carrier reads no field of the record. It hands
    each record value only to a module of :data:`BOUNDARY` or to a function of
    its own (:func:`_carrier_faults`)."""
    found = {
        module: faults
        for module in sorted(CARRIERS)
        if (faults := _carrier_faults(_module_path(module)))
    }

    assert not found, found


_CARRIER = """\
from katra.assertions import AssertionCatalog
from katra.graph_api import RecordGraph
from katra.system_model import SystemModel
from katra import evidence


def graph(model: SystemModel, catalog: AssertionCatalog | None) -> RecordGraph:
    return RecordGraph.of_extracted(model, catalog)


def prepared(model: SystemModel, catalog: AssertionCatalog | None) -> object:
    return graph(model, catalog=catalog), evidence.prepared_model(model, catalog)
"""


def test_a_carrier_that_only_hands_the_record_on_passes(tmp_path: Path) -> None:
    source = tmp_path / "carrier.py"
    source.write_text(_CARRIER)

    assert _carrier_faults(source) == []


@pytest.mark.parametrize(
    ("added", "fault"),
    [
        ("    return len(model.data_flows)", "line 16: data_flows"),
        ("    return model.model_dump_json()", "line 16: value model"),
        ("    return model", "line 16: value model"),
        ("    return catalog is None", "line 16: value catalog"),
        ("    return isinstance(model, SystemModel)", "line 16: SystemModel"),
        (
            (
                "    from katra import answer_effects\n"
                "    return answer_effects.capability_effects(model, {}, [], ())"
            ),
            "line 17: value model",
        ),
        ("    return str(model)", "line 16: value model"),
        ("    held: SystemModel = model\n    return held", "line 16: value model"),
    ],
)
def test_a_carrier_with_one_read_fails(tmp_path: Path, added: str, fault: str) -> None:
    """Each fixture adds one read of a record to a carrier that passes."""
    source = tmp_path / "reader.py"
    source.write_text(
        f"{_CARRIER}\n\n"
        "def read(model: SystemModel, catalog: AssertionCatalog | None) -> object:\n"
        f"{added}\n"
    )

    assert fault in _carrier_faults(source)


def test_a_carrier_keeps_no_record_in_a_field(tmp_path: Path) -> None:
    source = tmp_path / "store.py"
    source.write_text(f"{_CARRIER}\n\nclass Held:\n    model: SystemModel\n")

    assert _carrier_faults(source) == ["line 16: field model"]


@pytest.mark.parametrize(
    ("imported", "fault"),
    [
        ("from katra import system_model", "line 13: import katra.system_model"),
        (
            "import katra.system_model as model_types",
            "line 13: import katra.system_model",
        ),
        ("import katra\nkatra.system_model", "line 14: import katra.system_model"),
    ],
)
def test_a_carrier_that_imports_a_record_module_whole_fails(
    tmp_path: Path, imported: str, fault: str
) -> None:
    source = tmp_path / "whole.py"
    source.write_text(f"{_CARRIER}{imported}\n")

    assert _carrier_faults(source) == [fault]


def test_a_string_annotation_names_a_record_value(tmp_path: Path) -> None:
    source = tmp_path / "quoted.py"
    source.write_text(
        f"{_CARRIER}\n\n"
        "def read(model: 'SystemModel | None') -> str:\n"
        "    return model.model_dump_json()\n"
    )

    assert _carrier_faults(source) == ["line 16: value model"]


def test_a_string_in_an_annotation_that_is_no_expression_names_nothing(
    tmp_path: Path,
) -> None:
    source = tmp_path / "described.py"
    source.write_text(
        f"{_CARRIER}\n\n"
        "def read(kind: 'Literal[\"no fault\"]', note: 'Annotated[str, \"a line.\"]') -> None:\n"
        "    return None\n"
    )

    assert _carrier_faults(source) == []
