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
from pydantic import create_model

from katra import diagram_model, graph, graph_state
from katra.budgets import tokens_of
from katra.diagram_model import (
    DIAGRAM_BATCH_PARTS,
    MAX_DIAGRAM_BATCHES,
    MAX_DIAGRAM_PARTS,
    DiagramAnswerError,
    DiagramRows,
    EdgeRow,
    GroupRow,
    NodeRow,
    batch_rows,
    batches,
    build_model,
    checked_rows,
    drawn_parts,
    end_choices,
    fewest_elements,
    rows_text,
)
from katra.diagrams import DiagramRefusal, DiagramStructure, read_diagram
from katra.execution import GraphFailed
from katra.extraction_gate import parse_extraction
from katra.frameworks import PACKAGES
from katra.graph_api import RecordGraph
from katra.jobs import JobRecord, PipelineCompleted
from katra.prompt_bounds import (
    DiagramElementLimit,
    DiagramNodeUnnamed,
    DiagramPartLimit,
    InputTooLarge,
    NodePrompt,
    PromptBounds,
    check_diagram_size,
)
from katra.sections import extract_calls, extract_plan, plan_state
from katra.sources import Source
from katra.system_model import (
    ELEMENT_TYPE_ATTRIBUTE,
    DataStore,
    ExternalEntity,
    Process,
    emitted_model,
)
from tests.factories import (
    ScriptedLlm,
    adk_runner,
    sample_selection,
    scripted_usage,
    served_build,
)
from tests.factories import scripted_pipeline as build

LABEL = "Diagram"
#: Bounds with no node, for a check of the diagram counts alone.
NO_BOUNDS = PromptBounds(nodes={})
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
                interface_kind="unknown",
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
    return _gated_job({LABEL: text}, **overrides)


def _gated_job(texts: dict[str, str], **overrides: dict[str, object]):
    """The built model of the diagrams ``texts``, and the gate's reading of
    it, as the validate node reads the emission."""
    structures = {label: _structure(text) for label, text in texts.items()}
    model = build_model(structures, texts, _rows(structures, **overrides))
    gated, issues = parse_extraction(
        emitted_model(json.loads(model.model_dump_json())),
        sources=texts,
        diagrams=structures,
        archived=False,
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


def test_the_path_takes_each_parsed_diagram():
    """Each diagram that Mermaid's parser read takes the code path, also
    beside a text Source (ADR 0174). A refused diagram is text, and a job of
    text that fits one call keeps one call."""
    structure = _structure(CHECKOUT)
    refused = DiagramRefusal(refused="no", cause="reader")
    diagram = Source(kind="diagram", label=LABEL, text=CHECKOUT)
    notes = Source(kind="description", label="Notes", text="The shop sells books.")

    alone = extract_plan([diagram], {LABEL: structure})
    beside = extract_plan([diagram, notes], {LABEL: structure})

    assert alone is not None and (alone.drawn, alone.sections) == ((LABEL,), ())
    assert beside is not None and beside.drawn == (LABEL,)
    assert [s.source for s in beside.sections] == [notes]
    assert extract_plan([diagram], {LABEL: refused}) is None
    assert extract_plan([notes], {}) is None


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
    assert order.citations[0].excerpt == 'n2 -->|"submit order (gRPC)"| n3'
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
    assert (zone.name, zone.kind, zone.citations[0].excerpt) == (
        LABEL,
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
        interface_kind="unknown",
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

    with pytest.raises(DiagramElementLimit, match="at least 151 elements"):
        _checked_size([source], {LABEL: _structure(text)}, 0, NO_BOUNDS)


class _RowsLlm(ScriptedLlm):
    """A model that writes one fixed row for each part that its call lists."""

    reply: str = ""
    empty_batch: int | None = None

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        if llm_request.config.response_schema is not DiagramRows:
            # A model asked for another schema answers that schema, and the
            # rows below would fail it.
            raise ValueError(
                f"asked for {llm_request.config.response_schema!r}, not DiagramRows"
            )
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
                        "interface_kind": "unknown",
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
    assert f"nothing was written to {graph_state.STATE_EXTRACTED_MODEL!r}" in str(
        caught.value
    )


@pytest.mark.parametrize("step", ["checked_rows", "build_model"])
def test_rows_that_do_not_answer_each_part_fail_the_job_as_unmatched_rows(
    monkeypatch, step
):
    """A row fault is an answer with text, so it is no ``SilentNodeError``:
    rows that miss a part of a batch, and rows that build no model."""

    def unmatched(*args):
        raise DiagramAnswerError("no row for ['n1']")

    monkeypatch.setattr(diagram_model, step, unmatched)

    with pytest.raises(GraphFailed) as caught:
        _drive(LARGE)

    assert isinstance(caught.value.__cause__, graph.RowsAnswerError)
    assert caught.value.__cause__.node == graph.EXTRACT_NODE
    assert "do not give a model" in str(caught.value)


def test_a_change_of_the_batch_size_moves_the_instruction_digest(monkeypatch):
    before = build({})[0].instruction_sha256
    monkeypatch.setattr(diagram_model, "DIAGRAM_BATCH_PARTS", DIAGRAM_BATCH_PARTS + 1)

    assert build({})[0].instruction_sha256 != before


def test_a_change_of_the_rows_schema_moves_the_instruction_digest(monkeypatch):
    """A diagram batch asks for its own schema, which no node carries."""
    before = build({})[0].instruction_sha256
    changed = create_model("DiagramRows", __base__=DiagramRows, more=(str, ""))
    monkeypatch.setattr(diagram_model, "DiagramRows", changed)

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


@pytest.mark.parametrize(
    ("node_type", "entity_kind", "cls"),
    [
        ("process", "external-system", Process),
        ("data_store", "external-system", DataStore),
        ("external_entity", "human", ExternalEntity),
        ("external_entity", "external-system", ExternalEntity),
    ],
)
def test_each_node_type_and_entity_kind_builds_and_passes_the_gate(
    node_type, entity_kind, cls
):
    """A data store's ``data_classification`` is ``unknown``, and an
    External Entity takes the kind that its row gives."""
    text = "flowchart LR\n  a[Shop] --> b[Ledger]\n"

    _, gated, issues = _gated(text, p1={"type": node_type, "entity_kind": entity_kind})

    assert issues == []
    assert gated is not None
    (shop,) = [element for element in gated.elements() if element.name == "Shop"]
    assert isinstance(shop, cls)
    if isinstance(shop, ExternalEntity):
        assert shop.kind == entity_kind
    if isinstance(shop, DataStore):
        assert shop.data_classification == "unknown"


#: An architecture diagram: Mermaid gives its edges no label.
ARCHITECTURE = (
    "architecture-beta\n"
    "    service api(server)[Orders API]\n"
    "    service db(database)[Orders DB]\n"
    "    api:R --> L:db\n"
)


def test_a_process_row_decides_the_asvs_precondition_where_no_edge_has_a_label():
    """With no edge label, no flow states a protocol, so the precondition reads
    the ``interface_kind`` that the node row gives the process."""
    _, web, issues = _gated(ARCHITECTURE, p1={"interface_kind": "web"})
    _, silent, _ = _gated(ARCHITECTURE)

    assert issues == []
    assert web is not None and silent is not None
    precondition = PACKAGES["asvs"].precondition
    assert precondition(RecordGraph.of_projected(web, None)) == "satisfied"
    assert precondition(RecordGraph.of_projected(silent, None)) == "undecidable"


@pytest.mark.parametrize("other", ["Auth-v2", "Auth"])
def test_names_that_share_a_slug_count_as_one_element(other):
    """The node ``Auth (v2)`` can take the name ``Auth (v2)``, whose slug is
    ``auth-v2``, or the name ``Auth``, whose slug is ``auth``. So it can be one
    element with a node named ``Auth-v2`` or ``Auth``, and the two edges to
    ``Shop`` can be one flow. ``Auth`` shares the second slug of ``Auth (v2)``,
    so the count joins the two slugs of one node."""
    text = f'flowchart LR\n  a["Auth (v2)"] --> c[Shop]\n  b[{other}] --> c\n'

    assert fewest_elements([_structure(text)]) == 3


def test_a_group_label_with_no_ascii_name_takes_the_name_its_row_gives():
    text = "flowchart LR\n  subgraph g[内部网络]\n    a[Shop]\n  end\n"

    model, _, issues = _gated(text, p1={"name": "internal network"})

    assert issues == []
    (zone,) = model.trust_boundaries
    assert zone.name == "internal network"
    (shop,) = model.processes
    assert shop.trust_zone == zone.id


def test_each_diagram_with_no_zone_gets_its_own_zone():
    second = "flowchart LR\n  a[Batch job] --> b[Archive]\n"

    model, _, issues = _gated_job({LABEL: CHECKOUT, "Second": second})

    assert issues == []
    zones = {zone.id: zone.name for zone in model.trust_boundaries}
    assert "Second" in zones.values()
    by_name = {element.name: element.trust_zone for element in model.processes}
    assert zones[by_name["Batch job"]] == zones[by_name["Archive"]] == "Second"
    assert zones[by_name["order service"]] == "Trust zone: core services"


def test_the_element_check_admits_its_limit():
    text = "flowchart LR\n" + "\n".join(f"  n{i}[Node {i}]" for i in range(150))
    source = Source(kind="diagram", label=LABEL, text=text)

    assert _checked_size([source], {LABEL: _structure(text)}, 0, NO_BOUNDS) == (
        sum(
            len(rows.encode())
            for rows in batch_rows(drawn_parts({LABEL: _structure(text)}))
        )
    )


def _grouped(nested: bool) -> str:
    """150 nodes, each in a group of its own: 300 parts. ``nested`` puts one
    group in another group, for 301 parts and still 150 nodes."""
    lines = ["flowchart LR"]
    for i in range(150):
        if nested and i == 0:
            lines += ["  subgraph outer[Outer]", "    subgraph g0[Group 0]"]
            lines += ["      n0[Node 0]", "    end", "  end"]
        else:
            lines += [f"  subgraph g{i}[Group {i}]", f"    n{i}[Node {i}]", "  end"]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("nested", [False, True])
def test_the_part_check_admits_its_limit_and_refuses_one_more(nested):
    text = _grouped(nested)
    structure = _structure(text)
    parts = drawn_parts({LABEL: structure})
    assert len(parts) == MAX_DIAGRAM_PARTS + nested
    assert fewest_elements([structure]) == 150
    source = Source(kind="diagram", label=LABEL, text=text)

    if nested:
        with pytest.raises(DiagramPartLimit, match="301 nodes, groups and edges"):
            _checked_size([source], {LABEL: structure}, 0, NO_BOUNDS)
    else:
        _checked_size([source], {LABEL: structure}, 0, NO_BOUNDS)


#: The shape that made the rows text grow with the members of a group: 100
#: nodes with long labels in one group, and an edge from each to the group.
PROBE = (
    "flowchart LR\n  subgraph g[Back office]\n"
    + "".join(f"    n{i}[{'x' * 500} {i}]\n" for i in range(100))
    + "  end\n"
    + "".join(f"  n{i} --> g\n" for i in range(100))
)


def test_an_edge_to_a_group_lists_its_members_by_ref_only():
    """An edge row that ends at a group lists each member by its ref and its
    diagram ID, never by its label, so the largest batch grows with the
    members and not with their labels."""
    parts = drawn_parts({LABEL: _structure(PROBE)})
    rows = batch_rows(parts)

    assert "x" * 500 not in rows[-1]
    # 14 edge rows of 100 short choices each.
    assert max(len(text.encode()) for text in rows) < 50_000


def _checked_size(sources, readings, input_bytes, bounds) -> int:
    """:func:`check_diagram_size` over the plan that the seed writes."""
    return check_diagram_size(
        readings, input_bytes, bounds, plan_state(sources, readings)
    )


def _extract_bounds(limit: int) -> PromptBounds:
    return PromptBounds(
        nodes={
            graph.EXTRACT_NODE: NodePrompt(
                binding="base",
                instruction_bytes=5_000,
                batch_instruction_bytes=4_000,
                input_limit=limit,
                calls=MAX_DIAGRAM_BATCHES,
            )
        }
    )


def test_the_admission_counts_the_rows_of_the_largest_batch():
    """A batch prompt holds the sources, the batch instruction and its rows.
    It is refused one token over its model's limit, and admitted at it."""
    structure = _structure(PROBE)
    source = Source(kind="diagram", label=LABEL, text=PROBE)
    rows = batch_rows(drawn_parts({LABEL: structure}))
    largest = 1_000 + 4_000 + max(len(text.encode()) for text in rows)

    with pytest.raises(InputTooLarge, match="one batch prompt holds"):
        _checked_size(
            [source], {LABEL: structure}, 1_000, _extract_bounds(tokens_of(largest) - 1)
        )
    admitted = _checked_size(
        [source], {LABEL: structure}, 1_000, _extract_bounds(tokens_of(largest))
    )
    assert admitted == sum(len(text.encode()) for text in rows)


def test_the_admission_counts_the_batch_instruction_of_each_extract_call():
    """``extract`` and ``assert`` have a batch row, and the instruction bytes
    of ``extract`` count its batch instruction once for each of its calls."""
    pipeline, _ = build({})
    extract = pipeline.prompt_bounds.nodes[graph.EXTRACT_NODE]

    assert graph.ASSERT_NODE in graph.batched_nodes()
    assert graph.EXTRACT_NODE in graph.batched_nodes()
    assert extract.calls == extract_calls()
    assert extract.all_bytes() == max(
        extract.instruction_bytes, extract.batch_instruction_bytes * extract.calls
    )


@pytest.mark.parametrize(
    "texts",
    [
        pytest.param(
            {
                "Payments": "flowchart LR\n  b[Batch job] --> c[Archive]\n",
                "Other": "flowchart LR\n  subgraph g[Payments]\n    a[Card vault]\n  end\n",
            },
            id="a source label equal to a group name",
        ),
        pytest.param(
            {
                "a b": "flowchart LR\n  b[Batch job] --> c[Archive]\n",
                "a-b": "flowchart LR\n  b[Mailer] --> c[Outbox]\n",
            },
            id="two source labels with one slug",
        ),
    ],
)
def test_two_parts_never_share_one_zone(texts):
    """Each zone is its own part's, so the elements of one diagram never sit
    in the zone of another."""
    model, _, issues = _gated_job(texts)

    assert issues == []
    assert len(model.trust_boundaries) == 2
    zones = {element.citations[0].label: set() for element in model.processes}
    for element in model.processes:
        zones[element.citations[0].label].add(element.trust_zone)
    first, second = zones.values()
    assert len(first) == len(second) == 1
    assert first != second


def test_a_model_name_that_matches_another_zone_gets_a_zone_of_its_own():
    """A group label with no ASCII name takes the row's name, and a name that
    another group's zone holds gives a distinct zone."""
    text = (
        "flowchart LR\n  subgraph g[Payments]\n    a[Card vault]\n  end\n"
        "  subgraph h[内部网络]\n    b[Ledger]\n  end\n"
    )

    model, _, issues = _gated(text, p2={"name": "Payments"})

    assert issues == []
    assert sorted(zone.name for zone in model.trust_boundaries) == [
        "Payments",
        "Payments 2",
    ]
    by_name = {element.name: element.trust_zone for element in model.processes}
    assert by_name["Card vault"] != by_name["Ledger"]


def test_the_admission_refuses_a_node_with_no_ascii_name():
    """No element can take a name that the gate matches for the node, so the
    admission refuses the diagram before any model call, and says what to
    change."""
    text = 'flowchart LR\n  a["数据库"] --> b[Shop]\n'
    source = Source(kind="diagram", label=LABEL, text=text)

    with pytest.raises(DiagramNodeUnnamed, match="'a' of the diagram 'Diagram'"):
        _checked_size([source], {LABEL: _structure(text)}, 0, NO_BOUNDS)
