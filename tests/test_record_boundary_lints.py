"""The boundary of the stored record of a job (ADR 0179, section 4).

A consumer reads the System Model and the assertion catalog through
:mod:`katra.graph_api`. Only a module of :data:`BOUNDARY` reads the two
records directly. Each other module of ``src/katra`` that reads them is in
:data:`MIGRATING`, and an entry that no longer reads them fails. The boundary
changes only by an ADR that amends ADR 0179.

A module **reads the records** where it imports a name from a record module
that is not vocabulary, or where it reads an attribute of
:data:`RECORD_ATTRIBUTES`. Vocabulary is a closed set or a sentinel: a
``Literal`` type, a text constant, or a tuple or a frozenset of text. The
attribute rule reads the name only, so a read of the same name on another
object counts too.
"""

from __future__ import annotations

import ast
import importlib
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Literal, get_origin

import pytest

from katra.assertions import AssertionCatalog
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

#: The modules that read the records by design (ADR 0179, section 4): the
#: record modules, the validity gate, the writers, the readers that the
#: adapter calls, and the adapter.
BOUNDARY = frozenset(
    {
        "katra.system_model",
        "katra.assertions",
        "katra.validation",
        "katra.extraction_gate",
        "katra.fact_writes",
        "katra.merge",
        "katra.graph",
        "katra.diagram_model",
        "katra.field_capabilities",
        "katra.readings",
        "katra.analysis",
        "katra.evidence",
        "katra.graph_api",
    }
)

#: The modules that read the records and move to the typed graph API.
MIGRATING = frozenset(
    {
        "katra",
        "katra.answer_effects",
        "katra.answer_forms",
        "katra.answer_shares",
        "katra.answer_state",
        "katra.api",
        "katra.assertion_use",
        "katra.basis",
        "katra.candidates",
        "katra.capability_reader",
        "katra.carried_renames",
        "katra.claim_identity",
        "katra.claims",
        "katra.controls",
        "katra.coverage",
        "katra.critic",
        "katra.critic_round",
        "katra.detected_facts",
        "katra.domains",
        "katra.early_questions",
        "katra.element_hues",
        "katra.fact_answers",
        "katra.fan_in",
        "katra.fixes",
        "katra.frameworks",
        "katra.frameworks.asvs.record",
        "katra.frameworks.asvs.rules",
        "katra.frameworks.stride",
        "katra.frameworks.stride.record",
        "katra.job_controls",
        "katra.job_deadline",
        "katra.jobs",
        "katra.links",
        "katra.mermaid",
        "katra.open_facts",
        "katra.pipeline",
        "katra.preparation",
        "katra.prompts",
        "katra.protocol_defaults",
        "katra.question_kinds",
        "katra.questions",
        "katra.reading_origins",
        "katra.report",
        "katra.report_changes",
        "katra.report_conditions",
        "katra.report_marks",
        "katra.smoke",
        "katra.tag_classification",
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


def _vocabulary(module: str, name: str) -> bool:
    """Whether ``name`` of the record module ``module`` is a closed set or a
    sentinel."""
    value = getattr(importlib.import_module(module), name)
    if get_origin(value) is Literal or isinstance(value, str):
        return True
    return isinstance(value, tuple | frozenset) and all(
        isinstance(member, str) for member in value
    )


@cache
def record_reads() -> dict[str, Counter[str]]:
    """Each module of ``src/katra`` that reads the records, with its reads."""
    found: dict[str, Counter[str]] = {}
    for path in _service_files():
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
                    if not _vocabulary(node.module, alias.name)
                )
            elif isinstance(node, ast.Import):
                reads.update(
                    f"import {alias.name}"
                    for alias in node.names
                    if alias.name in RECORD_MODULES
                )
            elif isinstance(node, ast.Attribute) and node.attr in RECORD_ATTRIBUTES:
                reads[f".{node.attr}"] += 1
        if reads:
            found[module_name(path)] = reads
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
    """The list holds 49 modules at most. ADR 0179 rules that the list only
    becomes shorter, so a change that moves a module lowers this bound."""
    assert len(MIGRATING) <= 49


def test_the_boundary_and_the_list_name_modules_apart() -> None:
    held = {module_name(path) for path in _service_files()}

    assert BOUNDARY <= held and not BOUNDARY & MIGRATING


def test_each_record_attribute_is_an_attribute_of_a_record() -> None:
    record_classes = (SystemModel, AssertionCatalog, *ELEMENT_CLASSES.values())
    held = {name for cls in record_classes for name in dir(cls)} | {
        name for cls in record_classes for name in cls.model_fields
    }

    assert RECORD_ATTRIBUTES <= held, sorted(RECORD_ATTRIBUTES - held)


def test_a_closed_set_is_vocabulary_and_a_table_is_a_read() -> None:
    assert _vocabulary("katra.assertions", "PredicateName")
    assert _vocabulary("katra.system_model", "UNKNOWN")
    assert _vocabulary("katra.assertions", "GRAPH_BOUND")
    assert not _vocabulary("katra.assertions", "REGISTRY")
    assert not _vocabulary("katra.assertions", "settled")
