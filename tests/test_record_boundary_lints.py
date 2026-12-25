"""The boundary of the stored record of a job (ADR 0179, section 4, as ADR
0184 amends it).

A consumer reads the System Model and the assertion catalog through
:mod:`katra.graph_api`. Only a module of :data:`BOUNDARY` reads the two
records directly. Each other module of ``src/katra`` that reads them is in
:data:`MIGRATING`, and an entry that no longer reads them fails. The boundary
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
        "katra.assertions",
        "katra.diagram_model",
        "katra.evidence",
        "katra.extraction_gate",
        "katra.fact_writes",
        "katra.field_capabilities",
        "katra.graph",
        "katra.graph_api",
        "katra.jobs",
        "katra.merge",
        "katra.pipeline",
        "katra.readings",
        "katra.system_model",
        "katra.tag_classification",
        "katra.validation",
    }
)

#: The modules of :data:`BOUNDARY` that only write the record or store it
#: (ADR 0184), each with the functions or the class that do it.
WRITERS_AND_STORES: dict[str, tuple[str, ...]] = {
    "katra.jobs": ("Checkpoint",),
    "katra.pipeline": ("_paused", "_seeded_state", "answered_state"),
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
            "referent_type",
        }
    ),
    "katra.system_model": frozenset(
        {
            "ATTRIBUTE_NAME_MAX_CHARS",
            "CONTROL_VALUE_MAX_CHARS",
            "ELEMENT_ID_MAX_CHARS",
            "ELEMENT_TYPE_NOUNS",
            "EXCERPT_MAX_CHARS",
            "FlowIdError",
            "PLAIN_ID_RE",
            "all_attribute_names",
            "element_prefix",
            "flow_id_version",
            "id_prefix",
            "is_zone",
            "make_element_id",
            "make_flow_id",
            "mentioned_ids",
            "parse_flow_id",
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
}

#: The modules that read the records and move to the typed graph API.
MIGRATING = frozenset(
    {
        "katra.answer_effects",
        "katra.answer_forms",
        "katra.answer_state",
        "katra.assertion_use",
        "katra.basis",
        "katra.candidates",
        "katra.capability_reader",
        "katra.carried_renames",
        "katra.claim_identity",
        "katra.claims",
        "katra.coverage",
        "katra.critic",
        "katra.critic_round",
        "katra.detected_facts",
        "katra.early_questions",
        "katra.fact_answers",
        "katra.fan_in",
        "katra.fixes",
        "katra.frameworks",
        "katra.frameworks.asvs.record",
        "katra.frameworks.asvs.rules",
        "katra.frameworks.stride",
        "katra.job_controls",
        "katra.job_deadline",
        "katra.links",
        "katra.open_facts",
        "katra.preparation",
        "katra.protocol_defaults",
        "katra.questions",
        "katra.reading_origins",
        "katra.report",
        "katra.report_changes",
        "katra.report_conditions",
        "katra.report_marks",
        "katra.target_batches",
    }
)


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
    outside = sorted(set(record_reads()) - BOUNDARY - MIGRATING)

    assert not outside, (
        "these modules read the System Model or the assertion catalog directly;"
        f" read the typed graph through katra.graph_api: {outside}"
    )


def test_each_migrating_module_still_reads_the_records() -> None:
    moved = sorted(MIGRATING - set(record_reads()))

    assert not moved, (
        f"these modules read no record; remove them from MIGRATING: {moved}"
    )


def test_the_list_of_modules_that_migrate_does_not_grow() -> None:
    """The list holds 35 modules. ADR 0179 rules that the list only becomes
    shorter, so a change that moves a module lowers this number."""
    assert len(MIGRATING) == 35


def test_the_boundary_and_the_list_name_modules_apart() -> None:
    held = {module_name(path) for path in _service_files()}

    assert BOUNDARY <= held and not BOUNDARY & MIGRATING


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
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in RECORD_MODULES
        for alias in node.names
        if not _not_a_read(node.module, alias.name)
    }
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
