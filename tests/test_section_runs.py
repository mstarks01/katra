"""A job whose text does not fit one ``extract`` call, run through the graph
with a scripted model (#2804, ADR 0174)."""

from __future__ import annotations

import asyncio
import json

import pytest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import Field

from katra import graph, merge
from katra.diagram_model import DiagramRows
from katra.diagrams import read_diagram
from katra.execution import GraphFailed
from katra.jobs import JobFailure, JobRecord, PipelineCompleted, failure_of
from katra.sections import MAX_SECTION_REASKS, plan_state, reserved_assert_calls
from katra.sources import DEFAULT_DESCRIPTION_LABEL, Source
from katra.system_model import SystemModel, emitted_model
from tests.factories import (
    DESCRIPTION_TEXT,
    ScriptedLlm,
    adk_runner,
    sample_selection,
    scripted_usage,
    served_build,
    valid_model,
)
from tests.factories import scripted_pipeline as build

#: Words that no element quotes, to push the text over one section.
FILLER = "The team reviews the plan each week. " * 27

TEXT = (
    f"Customers log in to the web app; customers log in from the browser. {FILLER}"
    f"\n\n{FILLER}\n\nThe web app runs on Cloud Run, and orders are stored in Postgres."
)


def _answer(groups: dict[str, list[str]]) -> dict[str, list[dict]]:
    """The elements of :func:`valid_model` that ``groups`` names, by ID, in
    the shape a model writes."""
    emitted = emitted_model(valid_model().model_dump(mode="json"))
    return {
        group: [e for e in emitted[group] if e["id"] in ids]
        for group, ids in groups.items()
    }


#: The first section names the web app, which the second describes.
FIRST = _answer(
    {
        "external_entities": ["entity:customer"],
        "data_flows": ["flow:entity:customer>process:web-app>login"],
        "trust_boundaries": ["boundary:internet"],
    }
) | {
    "processes": [
        {
            "id": "process:web-app",
            "name": "Web App",
            "technology": "unknown",
            "trust_zone": "unknown",
            "exposure": "unknown",
            "interface_kind": "unknown",
        }
    ]
}
SECOND = _answer(
    {
        "processes": ["process:web-app"],
        "data_stores": ["store:orders-db"],
        "data_flows": ["flow:process:web-app>store:orders-db>store-order"],
        "trust_boundaries": ["boundary:internal-network"],
    }
)


class _SectionsLlm(ScriptedLlm):
    """A model that answers each section call from the words of its section,
    and the join with no decision."""

    reply: str = ""
    #: The text of the user turn of each call.
    turns: list[str] = Field(default_factory=list)

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        self.turns.append(
            "".join(part.text or "" for part in llm_request.contents[-1].parts)
        )
        if "# Join of the Sections" in instruction:
            text = json.dumps({})
        elif "customers log in from the browser" in instruction:
            text = json.dumps(FIRST)
        else:
            text = json.dumps(SECOND)
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def _drive(sources: list[Source]):
    return _drive_capturing(sources, [])


def _drive_capturing(sources: list[Source], models: list):
    """:func:`_drive`, with the scripted model put in ``models`` first, so a
    test of a failed job can read its calls."""
    pipeline, _ = build({})
    agent = pipeline.model_agents()[graph.EXTRACT_NODE]
    model = _SectionsLlm(model=agent.canonical_model.model)
    models.append(model)
    agent.model = model
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=sources,
        system_name="Order Service",
        frameworks=sample_selection(),
    )
    record.transition("running")

    async def on_node(node: str) -> None:
        return None

    return asyncio.run(adk_runner(pipeline).run(record, on_node)), model


def test_a_job_in_sections_makes_one_call_for_each_and_one_join():
    outcome, model = _drive([Source.description(TEXT)])

    assert isinstance(outcome, PipelineCompleted)
    sections = [seen for seen in model.seen if "## Input in sections" in seen]
    joins = [seen for seen in model.seen if "# Join of the Sections" in seen]
    assert (len(sections), len(joins)) == (2, 1)
    report_model = outcome.report.system_model
    assert {e.id for e in report_model.elements()} == {
        e.id for e in valid_model().elements()
    }
    (web_app,) = report_model.processes
    assert [c.excerpt for c in web_app.citations] == ["the web app runs on Cloud Run"]
    assert all(
        c.label == DEFAULT_DESCRIPTION_LABEL
        for e in report_model.elements()
        for c in e.citations
    )
    (row,) = [row for row in outcome.report.nodes if row.node == graph.EXTRACT_NODE]
    assert row.usage.prompt_tokens == 3 * scripted_usage().prompt_token_count


def test_a_section_call_reads_its_own_section_alone():
    _, model = _drive([Source.description(TEXT)])

    first, second = (seen for seen in model.seen if "## Input in sections" in seen)
    assert "customers log in from the browser" in first
    assert "Cloud Run" not in first
    assert "Section 2 of 2 of one Source" in second


def test_a_diagram_never_reaches_a_text_call_and_no_text_a_diagram_batch():
    """In a job with a diagram that code models and a text Source, the text
    call reads the text alone, and each diagram batch the diagram alone."""
    diagram_text = "flowchart LR\n  a[Shop] --> b[Orders DB]\n"
    diagram = Source(kind="diagram", label="Map", text=diagram_text)
    notes = Source(kind="description", label="Notes", text="The shop sells books.")

    plan = plan_state([diagram, notes], {"Map": read_diagram(diagram_text)})

    assert plan is not None
    (unit,) = plan["texts"]
    assert unit["label"] == "Notes"
    assert "sells books" in unit["input"] and "flowchart" not in unit["input"]
    assert "flowchart" in plan["drawn_input"]
    assert "sells books" not in plan["drawn_input"]


def _failing_sections(monkeypatch, faults: int) -> None:
    """Make the model of the second section fail to validate ``faults``
    times, as an answer that the schema of the answer reads and the System
    Model refuses."""
    model_of = graph._section_model

    def section_model(answer, label, texts):
        if faults_left[0] and any(
            e["id"] == "store:orders-db" for e in answer.get("data_stores", [])
        ):
            faults_left[0] -= 1
            SystemModel.model_validate({"processes": [{"id": "bad"}]})
        return model_of(answer, label, texts)

    faults_left = [faults]
    monkeypatch.setattr(graph, "_section_model", section_model)


def test_a_section_answer_that_gives_no_model_gets_one_re_ask(monkeypatch):
    """Ruling M4: the same section call again, with the fault named."""
    _failing_sections(monkeypatch, 1)

    outcome, model = _drive([Source.description(TEXT)])

    assert isinstance(outcome, PipelineCompleted)
    sections = [seen for seen in model.seen if "## Input in sections" in seen]
    assert len(sections) == 3
    assert "fault" in model.turns[-2]


def test_a_second_fault_of_a_section_answer_fails_the_job_with_a_typed_failure(
    monkeypatch,
):
    _failing_sections(monkeypatch, 2)

    with pytest.raises(GraphFailed) as caught:
        _drive([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="section_answer_invalid")


def test_the_re_ask_holds_the_faults_as_data_and_no_value_of_the_answer(monkeypatch):
    _failing_sections(monkeypatch, 1)

    _, model = _drive([Source.description(TEXT)])

    (reask,) = [turn for turn in model.turns if "fault" in turn]
    assert "```" in reask
    assert "input_value" not in reask and "'bad'" not in reask


def test_a_job_gets_at_most_six_re_asks(monkeypatch):
    """F3: more section faults than the job's re-asks fail the job, and no
    re-ask is sent."""
    model_of = graph._section_model

    def always_failing(answer, label, texts):
        SystemModel.model_validate({"processes": [{"id": "bad"}]})
        return model_of(answer, label, texts)

    monkeypatch.setattr(graph, "_section_model", always_failing)
    paragraph = "The team reviews the plan each week. " * 30
    text = "\n\n".join([paragraph] * (MAX_SECTION_REASKS + 1))
    pipeline_model = []

    with pytest.raises(GraphFailed) as caught:
        _drive_capturing([Source.description(text)], pipeline_model)

    assert failure_of(caught.value) == JobFailure(kind="section_answers_invalid")
    (model,) = pipeline_model
    sections = [s for s in model.seen if "## Input in sections" in s]
    assert len(sections) == MAX_SECTION_REASKS + 1


def test_a_merge_that_fails_validation_fails_the_job_with_a_typed_failure(monkeypatch):
    """B: a ValidationError of the merge of a join answer, such as a union
    of tags above the bound, is the typed ``join_answer_invalid``."""

    def invalid(self, answer):
        SystemModel.model_validate({"processes": [{"id": "bad"}]})

    monkeypatch.setattr(merge.Assembly, "model", invalid)

    with pytest.raises(GraphFailed) as caught:
        _drive([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="join_answer_invalid")


def _no_model(*args) -> None:
    """The merge of answers that the System Model refuses."""
    SystemModel.model_validate({"processes": [{"id": "bad"}]})


def test_section_answers_that_do_not_assemble_fail_as_section_answers(monkeypatch):
    """The fault is of the section answers together, so the kind is
    ``section_answers_invalid`` and not that of one section."""
    monkeypatch.setattr(merge, "assemble", _no_model)

    with pytest.raises(GraphFailed) as caught:
        _drive([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="section_answers_invalid")


def test_a_merge_with_no_join_that_gives_no_model_fails_as_section_answers(
    monkeypatch,
):
    monkeypatch.setattr(merge.Assembly, "needs_join", lambda self: False)
    monkeypatch.setattr(merge.Assembly, "model", _no_model)

    with pytest.raises(GraphFailed) as caught:
        _drive([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="section_answers_invalid")


def test_a_merge_of_another_count_of_units_fails_as_section_answers(monkeypatch):
    """The merge names the elements of one unit, and ``assert`` makes two
    section calls."""
    monkeypatch.setattr(merge.Assembly, "elements_by_unit", lambda self, model: [[]])

    with pytest.raises(GraphFailed) as caught:
        _drive_asserting([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="section_answers_invalid")


def _row(subject: str, value: str, quote: str) -> dict:
    """One proposed ``authentication-mechanism`` row on ``subject``."""
    return {
        "subject_type": "component",
        "subject": subject,
        "predicate": "authentication-mechanism",
        "value": value,
        "basis": "stated",
        "quotes": [{"source_label": DEFAULT_DESCRIPTION_LABEL, "quote": quote}],
    }


class _SectionCallsLlm(ScriptedLlm):
    """A model of ``assert`` that answers each section call from the words
    of its section, and the one call of a job in one call with no row."""

    reply: str = ""

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        if "## Assertions of one section" not in instruction:
            rows = []
        elif "customers log in from the browser" in instruction:
            rows = [_row("process:web-app", "password", "log in to the web app")]
        else:
            rows = [_row("store:orders-db", "IAM", "orders are stored in Postgres")]
        yield LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=json.dumps({"assertions": rows}))],
            ),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def _drive_asserting(sources: list[Source], extract_llm=_SectionsLlm):
    """A job with the assertion pass, with scripted ``extract`` and ``assert``
    models: the outcome and the model of ``assert``."""
    pipeline, _ = build({}, assertions=True)
    agents = pipeline.model_agents()
    extract = agents[graph.EXTRACT_NODE]
    extract.model = extract_llm(model=extract.canonical_model.model)
    asserting = agents[graph.ASSERT_NODE]
    model = _SectionCallsLlm(model=asserting.canonical_model.model)
    asserting.model = model
    record = JobRecord.create(
        caller_role="member",
        assertion_pass=True,
        owner_id="idp|user-1",
        sources=sources,
        system_name="Order Service",
        frameworks=sample_selection(),
    )
    record.transition("running")

    async def on_node(node: str) -> None:
        return None

    return asyncio.run(adk_runner(pipeline).run(record, on_node)), model


def _section_calls(model) -> list[str]:
    return [seen for seen in model.seen if "## Assertions of one section" in seen]


def test_a_job_in_sections_makes_one_assert_call_for_each_section():
    """Each part reads its own section, and the System Model of the elements
    that its section names, all zones and the flows between those elements."""
    outcome, model = _drive_asserting([Source.description(TEXT)])

    assert isinstance(outcome, PipelineCompleted)
    first, second = _section_calls(model)
    assert len(model.seen) == 2
    stored = "orders are stored in Postgres"
    assert "customers log in from the browser" in first and stored not in first
    assert stored in second and "from the browser" not in second
    assert "store:orders-db" not in first and "entity:customer" not in second
    for part in (first, second):
        assert "boundary:internet" in part and "boundary:internal-network" in part
    assert "flow:entity:customer>process:web-app>login" in first
    assert "flow:entity:customer>process:web-app>login" not in second


def test_the_rows_of_every_section_call_reach_the_catalog():
    outcome, _ = _drive_asserting([Source.description(TEXT)])

    assert isinstance(outcome, PipelineCompleted)
    rows = {
        (row.subject, row.value) for row in outcome.report.assertions.catalog.entries
    }
    assert {("process:web-app", "password"), ("store:orders-db", "IAM")} <= rows


class _MixedLlm(_SectionsLlm):
    """:class:`_SectionsLlm`, which also writes a row for each diagram part
    that a batch lists: each node an external process, each edge a flow."""

    async def generate_content_async(self, llm_request, stream=False):
        if llm_request.config.response_schema is not DiagramRows:
            async for response in super().generate_content_async(llm_request):
                yield response
            return
        instruction = llm_request.config.system_instruction or ""
        listed = [
            json.loads(line)
            for line in instruction.splitlines()
            if line.startswith('{"ref"')
        ]
        node = {
            "type": "process",
            "type_stated": True,
            "entity_kind": "external-system",
            "interface_kind": "unknown",
            "technology": "unknown",
            "assets": [],
        }
        edge = {
            "direction": "forward",
            "protocol": "unknown",
            "operations": "unknown",
            "assets": [],
            "name": "send data",
        }
        rows = {
            "nodes": [{"ref": p["ref"], **node} for p in listed if p["part"] == "node"],
            "groups": [
                {
                    "ref": p["ref"],
                    "trust_zone": True,
                    "kind": "network",
                    "name": p["label"],
                }
                for p in listed
                if p["part"] == "group"
            ],
            "edges": [{"ref": p["ref"], **edge} for p in listed if p["part"] == "edge"],
        }
        yield LlmResponse(
            content=types.Content(
                role="model", parts=[types.Part(text=json.dumps(rows))]
            ),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def test_a_mixed_job_makes_one_more_assert_call_for_its_diagrams():
    diagram_text = (
        "flowchart LR\n  subgraph Office\n    a[Billing] --> b[Ledger]\n  end\n"
    )
    sources = [
        Source(kind="diagram", label="Map", text=diagram_text),
        Source.description(TEXT),
    ]
    outcome, model = _drive_asserting(sources, extract_llm=_MixedLlm)

    assert isinstance(outcome, PipelineCompleted)
    calls = _section_calls(model)
    assert len(calls) == 3
    assert "flowchart" in calls[0] and "customers log in" not in calls[0]


class _WholeLlm(_SectionsLlm):
    """A model of ``extract`` that answers its one call with the whole
    :func:`valid_model`."""

    async def generate_content_async(self, llm_request, stream=False):
        self.seen.append(llm_request.config.system_instruction or "")
        text = json.dumps(emitted_model(valid_model().model_dump(mode="json")))
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=text)]),
            model_version=served_build(self.model),
            usage_metadata=scripted_usage(),
        )


def test_a_job_of_one_call_keeps_its_one_assert_call():
    outcome, model = _drive_asserting(
        [Source.description(DESCRIPTION_TEXT)], extract_llm=_WholeLlm
    )

    assert isinstance(outcome, PipelineCompleted)
    assert len(model.seen) == 1 and _section_calls(model) == []


def test_the_callback_makes_the_calls_that_the_admission_reserves():
    """One reader counts the section calls of ``assert``: the callback makes
    as many as :func:`~katra.sections.reserved_assert_calls` reserves."""
    diagram_text = (
        "flowchart LR\n  subgraph Office\n    a[Billing] --> b[Ledger]\n  end\n"
    )
    for sources, llm in (
        ([Source.description(TEXT)], _SectionsLlm),
        (
            [
                Source(kind="diagram", label="Map", text=diagram_text),
                Source.description(TEXT),
            ],
            _MixedLlm,
        ),
    ):
        plan = plan_state(
            sources,
            {s.label: read_diagram(s.text) for s in sources if s.kind == "diagram"},
        )
        _, model = _drive_asserting(sources, extract_llm=llm)

        assert len(_section_calls(model)) == reserved_assert_calls(plan)


def test_a_merge_that_names_another_count_of_units_fails_the_job_typed(monkeypatch):
    monkeypatch.setattr(
        merge.Assembly,
        "elements_by_unit",
        lambda self, model: [[]],
    )

    with pytest.raises(GraphFailed) as raised:
        _drive_asserting([Source.description(TEXT)])

    failure = failure_of(raised.value)
    assert isinstance(failure, JobFailure)
    assert failure.kind == "section_answers_invalid"


def test_each_view_reads_the_model_after_the_repair():
    """An element that the repair renamed maps to its new ID, and an element
    that the repair added reaches every view."""
    merged = emitted_model(valid_model().model_dump(mode="json"))
    repaired = json.loads(json.dumps(merged))
    (store,) = repaired["data_stores"]
    store["id"] = "store:orders"
    for flow in repaired["data_flows"]:
        flow["destination"] = flow["destination"].replace(
            "store:orders-db", "store:orders"
        )
    repaired["processes"].append(
        {**repaired["processes"][0], "id": "process:cache", "name": "Cache"}
    )

    first, second = graph.section_views(
        repaired, merged, [["entity:customer", "process:web-app"], ["store:orders-db"]]
    )

    assert _held(first) == {"entity:customer", "process:web-app", "process:cache"}
    assert _held(second) == {"store:orders", "process:cache"}


def _held(view: dict) -> set[str]:
    """The IDs of the components and the data stores of ``view``."""
    return {
        element["id"]
        for group in ("external_entities", "processes", "data_stores")
        for element in view[group]
    }
