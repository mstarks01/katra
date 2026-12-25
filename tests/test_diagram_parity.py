"""The diagram, the hues and the domain packs read the typed graph (ADR 0179).

``tests/fixtures/diagram-parity.json`` holds each parity input and the digest
of what the diagram modules give for it. The inputs are the inputs of
``tests/fixtures/stride-rule-parity.json``, and
:func:`tests.test_stride_rule_parity.record` reads each one.

The digest is the SHA-256 of the JSON form of the Mermaid text, the styled
Mermaid text, the hues, the evidence of each domain pack and the selected
packs, on the typed graph of the prepared model. After a change on purpose to
one of them or to a corpus case, read the new outputs, then write each digest
again with
``python -m tests.test_diagram_parity --write``.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from katra.assertions import AssertionCatalog
from katra.domains import pack_evidence, select_domain_packs
from katra.element_hues import element_hues
from katra.evidence import prepared_view
from katra.graph_api import RecordGraph, SystemGraph
from katra.mermaid import model_mermaid, styled_mermaid
from katra.system_model import SystemModel
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import FIXTURES, fixture, record_graph
from tests.test_stride_rule_parity import (
    corpus_records,
    name_of,
    read_inputs,
    record,
)
from tests.test_stride_rule_parity import parity as stride_inputs

PARITY = Path(__file__).parent / "fixtures" / "diagram-parity.json"


@cache
def parity() -> list[dict[str, Any]]:
    return read_inputs(PARITY)


def outputs(graph: SystemGraph) -> dict[str, Any]:
    """What each diagram module gives on ``graph``."""
    return {
        "mermaid": model_mermaid(graph),
        "styled": styled_mermaid(graph),
        "hues": element_hues(graph),
        "evidence": pack_evidence(graph),
        "packs": list(select_domain_packs(graph)),
    }


def digest(model: SystemModel, catalog: AssertionCatalog | None) -> str:
    text = json.dumps(outputs(record_graph(model, catalog)))
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("entry", parity(), ids=name_of)
def test_the_outputs_of_each_parity_input_hold_their_digest(entry):
    assert digest(*record(entry)) == entry["digest"], (
        "the diagram outputs of this input changed; read them, then run"
        " python -m tests.test_diagram_parity --write"
    )


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_the_graph_of_the_projected_model_gives_the_same_outputs(name):
    """A Report holds the projected model, and its graph gives what the graph
    of the extracted model gives."""
    model, catalog = corpus_records()[name]
    held = AssertionCatalog() if catalog is None else catalog
    projected = prepared_view(model, held)[0]

    assert outputs(RecordGraph.of_projected(projected, catalog)) == outputs(
        record_graph(model, catalog)
    )


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_the_outputs_are_the_same_on_the_second_implementation_of_each_case(name):
    model, catalog = corpus_records()[name]

    assert outputs(record_graph(model, catalog)) == outputs(
        MemoryGraph(memory_record(model, catalog))
    )


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_outputs_are_the_same_on_the_second_implementation(name):
    model, catalog = fixture(name)

    assert outputs(record_graph(model, catalog)) == outputs(
        MemoryGraph(memory_record(model, catalog))
    )


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.test_diagram_parity --write")
    held = [entry | {"digest": digest(*record(entry))} for entry in stride_inputs()]
    rows = ",\n".join(json.dumps(entry, separators=(",", ":")) for entry in held)
    PARITY.write_text('{"inputs": [\n' + rows + "\n]}\n")
