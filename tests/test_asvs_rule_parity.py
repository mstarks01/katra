"""The ASVS Candidate rules read the typed graph (ADR 0179).

``tests/fixtures/asvs-rule-parity.json`` holds the digest of the ASVS
Candidates of each parity input of ``tests/fixtures/parity-inputs.json``, by
the name of the input. :func:`tests.test_stride_rule_parity.record` reads each
input.

After a change on purpose to a rule, to a corpus model or to the reference
facts of a case, read the new Candidates, then write each digest again with
``python -m tests.test_asvs_rule_parity --write``.
"""

from __future__ import annotations

import gc
from pathlib import Path

import pytest

from katra import graph_api
from katra.frameworks import PACKAGES
from tests.graph_memory import MemoryGraph, memory_record
from tests.test_graph_api import FIXTURES, fixture, record_graph
from tests.test_stride_rule_parity import (
    candidates,
    corpus_records,
    fired,
    name_of,
    parity,
    read_digests,
    record,
    write_digests,
)

ASVS = PACKAGES["asvs"]
PARITY = Path(__file__).parent / "fixtures" / "asvs-rule-parity.json"


@pytest.mark.parametrize("entry", parity(), ids=name_of)
def test_the_asvs_candidates_of_each_parity_input_hold_their_digest(entry):
    assert candidates(*record(entry), ASVS) == read_digests(PARITY)[name_of(entry)], (
        "the ASVS Candidates of this input changed; read them, then run"
        " python -m tests.test_asvs_rule_parity --write"
    )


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
    """The text of a graph that the presence tests read
    (:func:`~katra.graph_api.graph_text`) stays only while the graph lives."""
    model, catalog = fixture(min(FIXTURES))
    graph = record_graph(model, catalog)
    for rule in ASVS.rules:
        list(rule.find_on_graph(graph))
    gc.collect()
    held = len(graph_api._TEXTS)

    del graph
    gc.collect()

    assert held >= 1
    assert len(graph_api._TEXTS) == held - 1


if __name__ == "__main__":
    import sys

    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.test_asvs_rule_parity --write")
    write_digests(PARITY, lambda held: candidates(*held, ASVS))
