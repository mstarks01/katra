"""A job whose text does not fit one ``extract`` call, run through the graph
with a scripted model (#2804, ADR 0174)."""

from __future__ import annotations

import asyncio
import json

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from katra import graph
from katra.diagrams import read_diagram
from katra.jobs import JobRecord, PipelineCompleted
from katra.sections import plan_state
from katra.sources import DEFAULT_DESCRIPTION_LABEL, Source
from katra.system_model import emitted_model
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

    async def generate_content_async(self, llm_request, stream=False):
        instruction = llm_request.config.system_instruction or ""
        self.seen.append(instruction)
        if "# Join of the Sections" in instruction:
            text = json.dumps({"same": []})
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
    pipeline, _ = build({})
    agent = pipeline.model_agents()[graph.EXTRACT_NODE]
    model = _SectionsLlm(model=agent.canonical_model.model)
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
    assert unit["label"] is None
    assert "sells books" in unit["input"] and "flowchart" not in unit["input"]
    assert "flowchart" in plan["drawn_input"]
    assert "sells books" not in plan["drawn_input"]
