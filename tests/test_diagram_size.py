"""A diagram's reading grows with the diagram, and the extraction input
still holds every edge (#2503, ADR 0156)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from katra.execution import seed_state
from katra.graph_state import STATE_INPUT_TEXT
from katra.sources import Source

#: One label of 1,000 bytes.
LABEL = "x" * 1000

#: Mermaid's most edges, 25 × 20, all under one label: the diagram of #2503.
CROSS = Source(
    kind="diagram",
    label="Cross",
    text=(
        "flowchart LR\n  "
        + " & ".join(f"a{i}" for i in range(25))
        + f" -->|{LABEL}| "
        + " & ".join(f"b{j}" for j in range(20))
        + "\n"
    ),
)


def structure_of(input_text: str) -> str:
    """The structure that the input text holds after its one diagram: the
    body of the last fenced block."""
    lines = input_text.splitlines()
    fence = lines[-1]
    opening = len(lines) - 2 - lines[-2::-1].index(fence)
    return "\n".join(lines[opening + 1 : -1])


def reading_of(input_text: str) -> dict:
    """The structure after the input's one diagram, parsed."""
    return json.loads(structure_of(input_text))


class TestACrossProductOfEdges:
    """``a & b --> c & d`` makes one edge for each pair."""

    def test_the_input_holds_the_label_once_in_the_diagram_and_once_in_its_reading(
        self,
    ):
        assert seed_state([CROSS])[STATE_INPUT_TEXT].count(LABEL) == 2

    def test_the_input_holds_every_edge(self):
        reading = reading_of(seed_state([CROSS])[STATE_INPUT_TEXT])
        ids = [row[1] for row in reading["parts"]]
        pairs = [
            (ids[source], ids[target], reading["labels"][label])
            for label, _, _, ends in reading["edges"]
            for source, target in ends
        ]
        assert sorted(pairs) == sorted(
            (f"a{i}", f"b{j}", LABEL) for i in range(25) for j in range(20)
        )


@pytest.mark.parametrize(
    "path", sorted(Path("evals/diagrams").glob("*.mmd")), ids=lambda path: path.stem
)
def test_an_honest_diagram_reads_within_twice_its_size(path):
    """The 20 corpus diagrams measure 0.84 to 1.09 bytes of structure for
    each byte of diagram, so twice the size holds a margin. The bound that the
    admission applies comes from the context windows (ADR 0156)."""
    source = Source(kind="diagram", label="d", text=path.read_text())
    structure = structure_of(seed_state([source])[STATE_INPUT_TEXT])
    assert len(structure.encode()) <= 2 * source.size_bytes()
