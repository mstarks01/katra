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
from katra.diagrams import read_diagram
from katra.execution import GraphFailed
from katra.jobs import JobFailure, JobRecord, PipelineCompleted, failure_of
from katra.sections import MAX_SECTION_REASKS, plan_state
from katra.sources import DEFAULT_DESCRIPTION_LABEL, Source
from katra.system_model import SystemModel, emitted_model
from tests.factories import (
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

    assert failure_of(caught.value) == JobFailure(kind="merge_answer_invalid")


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

    assert failure_of(caught.value) == JobFailure(kind="merge_answer_invalid")
    (model,) = pipeline_model
    sections = [s for s in model.seen if "## Input in sections" in s]
    assert len(sections) == MAX_SECTION_REASKS + 1


def test_a_merge_that_fails_validation_fails_the_job_with_a_typed_failure(monkeypatch):
    """B: a ValidationError of the merge, such as a union of tags above the
    bound, is the typed ``merge_answer_invalid``."""

    def invalid(self, answer):
        SystemModel.model_validate({"processes": [{"id": "bad"}]})

    monkeypatch.setattr(merge.Assembly, "model", invalid)

    with pytest.raises(GraphFailed) as caught:
        _drive([Source.description(TEXT)])

    assert failure_of(caught.value) == JobFailure(kind="merge_answer_invalid")
