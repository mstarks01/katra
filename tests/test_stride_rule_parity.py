"""The STRIDE Candidate rules read the typed graph (ADR 0179).

``tests/fixtures/stride-rule-parity.json`` holds each parity input and the
digest of its Candidates. An input is a corpus case without a catalog, a case
with its reference catalog, a stress variant of that case, or a record that
the answer path of the service wrote. A record of the answer path is a change
to its corpus case with the reference catalog. Each list in that change holds
an index into the list of the case for an item that the case holds, and the
item itself for each other item.

The digest is the SHA-256 of the JSON form of the Candidate sets of each lane,
as ``preparation`` fires them on the prepared model.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from evals.harness.paths import CORPUS_DIR
from evals.harness.reference import load_corpus
from evals.reference_facts import facts_path, load_facts, reference_catalog
from katra.assertions import (
    REGISTRY,
    UNIVERSAL_TERMS,
    UNKNOWN,
    AssertionCatalog,
    projected_attribute,
)
from katra.candidates import CandidateSet, Match, generate_candidates
from katra.evidence import prepared_view
from katra.execution import source_texts
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph, SystemGraph
from katra.parsing import table_entry
from katra.system_model import SystemModel
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import FIXTURES, fixture

STRIDE = PACKAGES["stride"]
PARITY = Path(__file__).parent / "fixtures" / "stride-rule-parity.json"

Record = tuple[SystemModel, AssertionCatalog | None]


def stressed(model: SystemModel, catalog: AssertionCatalog) -> Record:
    """The case with one more row that disagrees with a row of one value, a
    control that its first projected row contradicts, and the first zoned
    element in no zone."""
    entries = list(catalog.entries)
    for entry in catalog.entries:
        predicate = table_entry(REGISTRY, entry.predicate)
        others = sorted(predicate.terms - UNIVERSAL_TERMS - {entry.value})
        one_term = predicate.multiplicity == "one" and predicate.value == "term"
        if one_term and others and entry.value not in UNIVERSAL_TERMS:
            entries.append(entry.model_copy(update={"value": others[0]}))
            break
    dumped = model.model_dump(mode="json")
    controls = ("authentication", "encryption_in_transit", "encryption_at_rest")
    for entry in catalog.entries:
        attribute = projected_attribute(entry.predicate, entry.subject)
        if attribute in controls and entry.value != UNKNOWN and not entry.scope:
            opposite = "TLS 1.3" if entry.value == "absent" else "none"
            for group in ("data_flows", "data_stores"):
                for element in dumped[group]:
                    if element["id"] == entry.subject:
                        element[attribute] = opposite
            break
    for group in ("processes", "data_stores", "external_entities"):
        if dumped[group]:
            dumped[group][0]["trust_zone"] = UNKNOWN
            break
    return (
        SystemModel.model_validate(dumped),
        catalog.model_copy(update={"entries": entries}),
    )


def changed(base: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """``base`` with each key of ``change`` in its place."""
    found = dict(base)
    for key, value in change.items():
        if isinstance(value, list) and isinstance(base.get(key), list):
            found[key] = [
                base[key][item] if isinstance(item, int) else item for item in value
            ]
        else:
            found[key] = value
    return found


@cache
def corpus_records() -> dict[str, Record]:
    """Each corpus case by ``<kind>|<case>``: without a catalog, with its
    reference catalog, and its stress variant."""
    found: dict[str, Record] = {}
    for case in load_corpus(CORPUS_DIR):
        found[f"no-catalog|{case.id}"] = (case.model, None)
        if facts_path(CORPUS_DIR / case.id).is_file():
            catalog = reference_catalog(
                load_facts(CORPUS_DIR / case.id),
                case.model,
                source_texts(case.sources),
            )
            found[f"with-catalog|{case.id}"] = (case.model, catalog)
            found[f"stress|{case.id}"] = stressed(case.model, catalog)
    return found


@cache
def parity() -> list[dict[str, Any]]:
    held: list[dict[str, Any]] = json.loads(PARITY.read_text())["inputs"]
    return held


def record(entry: dict[str, Any]) -> Record:
    """The model and the catalog of one parity input."""
    if "change" not in entry:
        return corpus_records()[f"{entry['kind']}|{entry['case']}"]
    model, catalog = corpus_records()[f"with-catalog|{entry['case']}"]
    assert catalog is not None
    return (
        SystemModel.model_validate(
            changed(model.model_dump(mode="json"), entry["change"]["model"])
        ),
        AssertionCatalog.model_validate(
            changed(catalog.model_dump(mode="json"), entry["change"]["catalog"])
        ),
    )


def digest(found: dict[str, CandidateSet]) -> str:
    text = json.dumps(
        {lane: held.model_dump(mode="json") for lane, held in found.items()}
    )
    return hashlib.sha256(text.encode()).hexdigest()


def candidates(model: SystemModel, catalog: AssertionCatalog | None) -> str:
    """The digest of the Candidates on the prepared model, as ``preparation``
    fires the rules."""
    prepared = model if catalog is None else prepared_view(model, catalog)[0]
    return digest(generate_candidates(prepared, STRIDE.lanes, STRIDE.rules, catalog))


def _name(entry: dict[str, Any]) -> str:
    return f"{entry['kind']}|{entry['case']}|{entry['n']}"


@pytest.mark.parametrize("entry", parity(), ids=_name)
def test_the_candidates_of_each_parity_input_hold_their_digest(entry):
    assert candidates(*record(entry)) == entry["digest"]


def test_the_parity_inputs_hold_each_kind():
    kinds = {entry["kind"] for entry in parity()}

    assert {"no-catalog", "with-catalog", "stress"} <= kinds
    assert {"write:discard_row_answer", "write:discard_part_row"} <= kinds


def _fired(graph: SystemGraph) -> list[list[Match]]:
    """What each STRIDE rule finds on ``graph``, in rule order."""
    return [
        list(rule.find_on_graph(graph))
        for rule in STRIDE.rules
        if rule.find_on_graph is not None
    ]


def test_each_stride_rule_reads_the_typed_graph():
    assert all(rule.find_on_graph is not None for rule in STRIDE.rules)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_rules_find_the_same_on_the_second_implementation(name):
    model, catalog = fixture(name)

    assert _fired(RecordGraph(model, catalog)) == _fired(
        MemoryGraph(memory_record(model, catalog))
    )


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_the_rules_find_the_same_on_the_second_implementation_of_each_case(name):
    model, catalog = corpus_records()[name]

    assert _fired(RecordGraph(model, catalog)) == _fired(
        MemoryGraph(memory_record(model, catalog))
    )
