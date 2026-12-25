"""The ASVS Candidate rules read the typed graph (ADR 0179).

``tests/fixtures/asvs-rule-parity.json`` holds each parity input and the
digest of its ASVS Candidates. The inputs are the inputs of
``tests/fixtures/stride-rule-parity.json``, and
:func:`tests.test_stride_rule_parity.record` reads each one.

After a change on purpose to a rule, to a corpus model or to the reference
facts of a case, read the new Candidates, then write each digest again with
``python -m tests.test_asvs_rule_parity --write``.
"""

from __future__ import annotations

import gc
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from katra.frameworks import PACKAGES
from katra.frameworks.asvs import rules
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import FIXTURES, fixture, record_graph
from tests.test_stride_rule_parity import (
    candidates,
    corpus_records,
    fired,
    name_of,
    read_inputs,
    record,
    write_digests,
)
from tests.test_stride_rule_parity import parity as stride_inputs

ASVS = PACKAGES["asvs"]
PARITY = Path(__file__).parent / "fixtures" / "asvs-rule-parity.json"


@cache
def parity() -> list[dict[str, Any]]:
    return read_inputs(PARITY)


@pytest.mark.parametrize("entry", parity(), ids=name_of)
def test_the_asvs_candidates_of_each_parity_input_hold_their_digest(entry):
    assert candidates(*record(entry), ASVS) == entry["digest"], (
        "the ASVS Candidates of this input changed; read them, then run"
        " python -m tests.test_asvs_rule_parity --write"
    )


def test_the_asvs_parity_inputs_are_the_stride_parity_inputs():
    assert [{**entry, "digest": ""} for entry in parity()] == [
        {**entry, "digest": ""} for entry in stride_inputs()
    ]


def test_each_asvs_rule_reads_the_typed_graph():
    assert all(rule.find_on_graph is not None for rule in ASVS.rules)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_asvs_rules_find_the_same_on_the_second_implementation(name):
    model, catalog = fixture(name)

    assert fired(record_graph(model, catalog), ASVS) == fired(
        MemoryGraph(memory_record(model, catalog)), ASVS
    )


@pytest.mark.parametrize("name", sorted(corpus_records()))
def test_the_asvs_rules_find_the_same_on_the_second_implementation_of_each_case(
    name,
):
    model, catalog = corpus_records()[name]

    assert fired(record_graph(model, catalog), ASVS) == fired(
        MemoryGraph(memory_record(model, catalog)), ASVS
    )


def test_the_text_of_a_graph_goes_with_the_graph():
    """The presence tests keep the text of a graph only while the graph lives."""
    model, catalog = fixture(min(FIXTURES))
    graph = record_graph(model, catalog)
    for rule in ASVS.rules:
        list(rule.find_on_graph(graph))
    gc.collect()
    held = len(rules._TEXTS)

    del graph
    gc.collect()

    assert held >= 1
    assert len(rules._TEXTS) == held - 1


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.test_asvs_rule_parity --write")
    write_digests(PARITY, ASVS)
