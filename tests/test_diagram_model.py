"""Code builds the model of a job whose sources are diagrams (ADR 0173).

Code writes each element and flow from the structure that Mermaid's parser
read. A model writes one row for each part, in batches of
:data:`~katra.diagram_model.DIAGRAM_BATCH_PARTS`.
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import pytest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from katra import diagram_model, graph
from katra.compact import parse_extraction
from katra.diagram_model import (
    DIAGRAM_BATCH_PARTS,
    DiagramAnswerError,
    DiagramRows,
    EdgeRow,
    GroupRow,
    NodeRow,
    batches,
    build_model,
    checked_rows,
    drawn_parts,
    drawn_structures,
    end_choices,
    fewest_elements,
    rows_text,
)
from katra.diagrams import DiagramRefusal, DiagramStructure, read_diagram
from katra.execution import GraphFailed
from katra.jobs import JobRecord, PipelineCompleted
from katra.prompt_bounds import InputTooLarge, check_diagram_size
from katra.sources import ANSWERS_LABEL, Source
from katra.system_model import ELEMENT_TYPE_ATTRIBUTE
from tests.factories import (
    ScriptedLlm,
    adk_runner,
    sample_selection,
    scripted_usage,
    served_build,
)
from tests.factories import scripted_pipeline as build

LABEL = "Diagram"
CHECKOUT = Path("evals/diagrams/01-payments-checkout.mmd").read_text()


def _rows(
    structures: dict[str, DiagramStructure], **overrides: dict[str, object]
) -> dict[str, NodeRow | GroupRow | EdgeRow]:
    """A row for each part: each node a stated process, each group a network
    zone named by its label, each edge forward with no attribute."""
    rows: dict[str, NodeRow | GroupRow | EdgeRow] = {}
    for part in drawn_parts(structures):
        if part.kind == "node":
            rows[part.ref] = NodeRow(
                ref=part.ref,
                type="process",
                type_stated=True,
                entity_kind="external-system",
                technology="unknown",
                assets=[],
            )
        elif part.kind == "group":
            rows[part.ref] = GroupRow(
                ref=part.ref, trust_zone=True, kind="network", name=part.label
            )
        else:
            rows[part.ref] = EdgeRow(
                ref=part.ref,
                direction="forward",
                protocol="unknown",
                operations="unknown",
                assets=[],
                name="send data",
            )
    for ref, update in overrides.items():
        rows[ref] = rows[ref].model_copy(update=update)
    return rows


def _structure(text: str) -> DiagramStructure:
    reading = read_diagram(text)
    assert isinstance(reading, DiagramStructure)
    return reading


def _gated(text: str, **overrides: dict[str, object]):
    structures = {LABEL: _structure(text)}
    model = build_model(structures, {LABEL: text}, _rows(structures, **overrides))
    gated, issues = parse_extraction(
        json.loads(model.model_dump_json()),
        "full",
        sources={LABEL: text},
        diagrams=structures,
    )
    return model, gated, issues


def test_each_part_reaches_exactly_one_batch():
    """The union of the batches is the parts, in order, and no batch holds
    more than the batch size."""
    nodes = 2 * DIAGRAM_BATCH_PARTS + 3
    text = "flowchart LR\n" + "\n".join(f"  n{i}[Node {i}]" for i in range(nodes))
    parts = drawn_parts({LABEL: _structure(text), "Second": _structure(CHECKOUT)})

    cut = batches(parts)

    assert [part for batch in cut for part in batch] == parts
    assert len({part.ref for part in parts}) == len(parts)
    assert len(cut) == math.ceil(len(parts) / DIAGRAM_BATCH_PARTS)
    assert all(len(batch) <= DIAGRAM_BATCH_PARTS for batch in cut)


def test_the_path_takes_only_jobs_whose_sources_are_parsed_diagrams():
    structure = _structure(CHECKOUT)
    refused = DiagramRefusal(refused="no", cause="reader")

    assert drawn_structures([LABEL], {LABEL: structure}) == {LABEL: structure}
    assert drawn_structures([LABEL, ANSWERS_LABEL], {LABEL: structure}) == {
        LABEL: structure
    }
    assert drawn_structures([LABEL, "Notes"], {LABEL: structure}) is None
    assert drawn_structures([LABEL], {LABEL: refused}) is None
    assert drawn_structures([ANSWERS_LABEL], {}) is None


def test_code_writes_each_node_edge_and_zone_and_the_gate_passes_it():
    model, gated, issues = _gated(CHECKOUT)

    assert issues == []
    assert gated is not None
    assert sorted(element.name for element in model.processes) == [
        "card processor",
        "order service",
        "orders db",
        "receipt archive",
        "shopper",
        "storefront API",
    ]
    assert len(model.data_flows) == 5
    assert {flow.name for flow in model.data_flows} >= {"place order", "submit order"}
    (order,) = [flow for flow in model.data_flows if flow.name == "submit order"]
    assert order.source_excerpt == 'n2 -->|"submit order (gRPC)"| n3'
    assert order.description == "submit order (gRPC)"
    assert len(model.trust_boundaries) == 3
    assert all(e.trust_zone.startswith("boundary:") for e in model.processes)


def test_a_type_the_diagram_does_not_state_takes_an_assumption():
    model, _, issues = _gated(CHECKOUT, p4={"type_stated": False})

    assert issues == []
    (assumption,) = model.assumptions
    assert assumption.attribute == ELEMENT_TYPE_ATTRIBUTE
    assert assumption.element_id == "process:shopper"


def test_a_diagram_with_no_zone_gets_one_network_zone_that_holds_every_element():
    text = "flowchart LR\n  a[Shop] --> b[Ledger]\n"

    model, _, issues = _gated(text)

    assert issues == []
    (zone,) = model.trust_boundaries
    assert (zone.name, zone.kind, zone.source_excerpt) == (
        "system",
        "network",
        "flowchart LR",
    )
    assert {element.trust_zone for element in model.processes} == {zone.id}


def test_an_arrow_states_the_direction_and_a_row_decides_only_an_open_one():
    text = "flowchart LR\n  a[Shop] -->|pay| b[Ledger]\n  a <-->|sync| b\n"

    model, _, issues = _gated(
        text, p3={"direction": "backward"}, p4={"direction": "both"}
    )

    assert issues == []
    assert sorted((f.name, f.source, f.destination) for f in model.data_flows) == [
        ("pay", "process:shop", "process:ledger"),
        ("sync", "process:ledger", "process:shop"),
        ("sync", "process:shop", "process:ledger"),
    ]


def test_a_value_that_is_no_span_of_its_label_stays_unknown():
    text = 'flowchart LR\n  a["Orders DB (PostgreSQL)"] -->|"read (HTTPS)"| b[Shop]\n'

    model, _, _ = _gated(
        text,
        p1={"technology": "PostgreSQL"},
        p2={"technology": "Django"},
        p3={"protocol": "HTTPS"},
    )

    by_name = {process.name: process for process in model.processes}
    assert by_name["Orders DB"].technology == "PostgreSQL"
    assert by_name["Shop"].technology == "unknown"
    (flow,) = model.data_flows
    assert flow.protocol == "HTTPS"


def test_an_edge_end_at_a_group_takes_the_node_the_row_chooses():
    text = (
        "flowchart LR\n  subgraph g[Back office]\n    a[Ledger]\n  end\n"
        "  c[Shop] --> g\n"
    )

    model, _, issues = _gated(text, p4={"target": "p2"})

    assert issues == []
    (flow,) = model.data_flows
    assert (flow.source, flow.destination) == ("process:shop", "process:ledger")


def test_rows_that_miss_a_part_or_name_another_batch_fail():
    parts = drawn_parts({LABEL: _structure(CHECKOUT)})
    batch = parts[:2]
    node = NodeRow(
        ref=batch[0].ref,
        type="process",
        type_stated=True,
        entity_kind="human",
        technology="unknown",
        assets=[],
    )

    with pytest.raises(DiagramAnswerError, match="no row for"):
        checked_rows(batch, DiagramRows(nodes=[node]))
    stray = node.model_copy(update={"ref": parts[5].ref})
    with pytest.raises(DiagramAnswerError, match="outside the batch"):
        checked_rows(batch[:1], DiagramRows(nodes=[node, stray]))


def test_the_fewest_elements_count_names_and_pairs_of_names():
    text = "flowchart LR\n  a[Shop] --> b[Ledger]\n  c[Shop] --> b\n  b --> a\n"

    assert fewest_elements([_structure(text)]) == 3


def test_the_admission_refuses_diagrams_past_the_element_limit():
    text = "flowchart LR\n" + "\n".join(f"  n{i}[Node {i}]" for i in range(151))
    source = Source(kind="diagram", label=LABEL, text=text)

    with pytest.raises(InputTooLarge, match="at least 151 elements"):
        check_diagram_size([source], {LABEL: _structure(text)})


class _RowsLlm(ScriptedLlm):
    """A model that writes one fixed row for each part that its call lists."""

    reply: str = ""
    empty_batch: int | None = None

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        listed = [
            json.loads(line)
            for line in instruction.splitlines()
            if line.startswith('{"ref"')
        ]
        rows = {"nodes": [], "groups": [], "edges": []}
        for part in listed:
            if part["part"] == "node":
                rows["nodes"].append(
                    {
                        "ref": part["ref"],
                        "type": "process",
                        "type_stated": True,
                        "entity_kind": "external-system",
                        "technology": "unknown",
                        "assets": [],
                    }
                )
            elif part["part"] == "group":
                rows["groups"].append(
                    {
                        "ref": part["ref"],
                        "trust_zone": True,
                        "kind": "network",
                        "name": part["label"],
                    }
                )
            else:
                rows["edges"].append(
                    {
                        "ref": part["ref"],
                        "direction": "forward",
                        "protocol": "unknown",
                        "operations": "unknown",
                        "assets": [],
                        "name": "send data",
                    }
                )
        text = "" if len(self.seen) == self.empty_batch else json.dumps(rows)
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def _diagram_job(text: str) -> JobRecord:
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=[Source(kind="diagram", label=LABEL, text=text)],
        system_name="Order Service",
        frameworks=sample_selection(),
    )
    record.transition("running")
    return record


def _drive(text: str, empty_batch: int | None = None):
    pipeline, _ = build({})
    agent = pipeline.model_agents()[graph.EXTRACT_NODE]
    model = _RowsLlm(model=agent.canonical_model.model, empty_batch=empty_batch)
    agent.model = model

    async def on_node(node: str) -> None:
        return None

    outcome = asyncio.run(adk_runner(pipeline).run(_diagram_job(text), on_node))
    return outcome, model


#: A flowchart with more parts than one batch holds.
LARGE = "flowchart LR\n" + "\n".join(
    f"  n{i}[Node {i}] --> n{i + 1}[Node {i + 1}]" for i in range(DIAGRAM_BATCH_PARTS)
)


def test_extract_makes_one_call_for_each_batch_and_the_report_holds_each_part():
    parts = drawn_parts({LABEL: _structure(LARGE)})

    outcome, model = _drive(LARGE)

    assert isinstance(outcome, PipelineCompleted)
    assert len(model.seen) == math.ceil(len(parts) / DIAGRAM_BATCH_PARTS) == 3
    assert all("Diagram Part Rows" in seen for seen in model.seen)
    report_model = outcome.report.system_model
    assert len(report_model.processes) == DIAGRAM_BATCH_PARTS + 1
    assert len(report_model.data_flows) == DIAGRAM_BATCH_PARTS
    (row,) = [row for row in outcome.report.nodes if row.node == graph.EXTRACT_NODE]
    assert row.usage.prompt_tokens == 3 * scripted_usage().prompt_token_count


def test_a_batch_with_an_empty_answer_fails_the_job():
    with pytest.raises(GraphFailed) as caught:
        _drive(LARGE, empty_batch=2)

    assert isinstance(caught.value.__cause__, graph.SilentNodeError)
    assert caught.value.__cause__.node == graph.EXTRACT_NODE
    assert f"nothing was written to {graph.STATE_EXTRACTED_MODEL!r}" in str(
        caught.value
    )


def test_a_change_of_the_batch_size_moves_the_instruction_digest(monkeypatch):
    before = build({})[0].instruction_sha256
    monkeypatch.setattr(diagram_model, "DIAGRAM_BATCH_PARTS", DIAGRAM_BATCH_PARTS + 1)

    assert build({})[0].instruction_sha256 != before


def test_the_end_choices_read_each_node_once_at_the_part_limit(monkeypatch):
    """At the admission's part limit, with each edge at a group end, the
    rows of every batch and the build walk the groups above each node a fixed
    number of times, not once for each edge."""
    depth, nodes = 10, 60
    opened = "".join(f"  subgraph g{i}[Group {i}]\n" for i in range(depth))
    held = "".join(f"    n{i}[Node {i}]\n" for i in range(nodes))
    closed = "  end\n" * depth
    edges = "".join(f"  n{i % nodes} --> g0\n" for i in range(150 - depth - nodes))
    text = f"flowchart LR\n{opened}{held}{closed}{edges}"
    structures = {LABEL: _structure(text)}
    parts = drawn_parts(structures)
    assert len(parts) == 150
    walks = 0
    above = diagram_model._groups_above

    def counted(structure, index):
        nonlocal walks
        walks += 1
        return above(structure, index)

    monkeypatch.setattr(diagram_model, "_groups_above", counted)

    choices = end_choices(parts)
    for batch in batches(parts):
        rows_text(batch, choices)
    build_model(structures, {LABEL: text}, _rows(structures))

    assert walks <= 3 * nodes
