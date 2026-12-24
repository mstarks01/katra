"""Walk one job through the real graph, with scripted model answers.

Run it with no credentials, no network and no cost::

    KATRA_OFFLINE=1 uv run --locked python examples/walkthrough_offline.py

The graph, the validity gate, the preparation, the fan-in, the critic round and
the report assembly are the ones a paid job runs. Only the text that a model
would answer is a script here. The first answer holds a fault: its sign-in flow
goes to an element that does not exist. The gate refuses it, ``repair`` answers
one time, and the report holds the corrected flow.

``examples/README.md`` holds the reading map of the stages.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from google.adk.models import LlmRequest, LlmResponse
from google.adk.models.base_llm import BaseLlm
from google.genai import types

from katra import Report, Source, graph
from katra.deployment import ASSERTIONS_VAR, CAPABILITY_READER_VAR, Deployment
from katra.execution import GraphExecutor, GraphRun
from katra.graph_state import (
    CRITIC_ROLE,
    JOIN_ROLE,
    MERGE_ROLE,
    PARKED_DRAFTS,
    PARKED_PRECONDITION,
    RECRITIC_ROLE,
    REREVIEW_ROLE,
    ROUTER_ROLE,
    STATE_EXTRACTED_MODEL,
    STATE_FIRST_PASS,
    STATE_FRAMEWORK_OPTIONS,
    STATE_VALID_MODEL,
    STATE_VALIDATION_ISSUES,
    FrameworkNodes,
)
from katra.report import FrameworkSelection, InputRef, Job

LABEL = "Shop note"
TEXT = (
    "Customers sign in to the web shop with a password."
    " The web shop stores each order in the orders database."
    " Both run in the company network."
)
STRIDE = FrameworkNodes("stride")
#: The one line of the trace that the parallel lanes share.
LANES = "analyze_stride_*"
SPOOFING = next(lane.node_name for lane in STRIDE.lanes if lane.lane == "spoofing")

# Any configured pair builds the graph, because no adapter is made for it. The
# capability reader and the assertion pass are off, to keep the trace short.
SETTINGS = {
    "KATRA_MODEL_BASE_VENDOR": "openai",
    "KATRA_MODEL_BASE_MODEL": "gpt-4.1-mini",
    "KATRA_MODEL_STRONG_VENDOR": "openai",
    "KATRA_MODEL_STRONG_MODEL": "gpt-4.1",
    ASSERTIONS_VAR: "false",
    CAPABILITY_READER_VAR: "false",
}


# --- The script ------------------------------------------------------------


UNKNOWN = "unknown"
NETWORK = "boundary:company-network"


def element(element_id: str, name: str, quote: str, **fields: Any) -> dict[str, Any]:
    """One element as a model answers it, with its quote from the text."""
    return {
        "id": element_id,
        "name": name,
        "source_excerpt": quote,
        "source_label": LABEL,
    } | fields


def sign_in_flow(destination: str) -> dict[str, Any]:
    return element(
        f"flow:entity:customer>{destination}>sign-in",
        "Sign In",
        "Customers sign in to the web shop with a password",
        source="entity:customer",
        destination=destination,
        protocol=UNKNOWN,
        authentication={"state": "stated", "detail": "password"},
        data_description="a password",
        encryption_in_transit={"state": UNKNOWN},
    )


EXTRACTED = {
    "external_entities": [
        element(
            "entity:customer",
            "Customer",
            "Customers sign in to the web shop",
            kind="human",
            trust_zone=UNKNOWN,
        )
    ],
    "processes": [
        element(
            "process:web-shop",
            "Web Shop",
            "The web shop stores each order",
            technology=UNKNOWN,
            trust_zone=NETWORK,
            exposure=UNKNOWN,
            interface_kind="web",
        )
    ],
    "data_stores": [
        element(
            "store:orders-database",
            "Orders Database",
            "stores each order in the orders database",
            technology=UNKNOWN,
            trust_zone=NETWORK,
            data_classification=UNKNOWN,
            encryption_at_rest={"state": UNKNOWN},
        )
    ],
    "trust_boundaries": [
        element(
            NETWORK,
            "Company Network",
            "Both run in the company network",
            kind="network",
        )
    ],
    # The fault: no element has this ID.
    "data_flows": [sign_in_flow("process:login-service")],
}
# A repair answers only the element that the gate named.
REPAIRED = {"data_flows": [sign_in_flow("process:web-shop")]}
DRAFT = {
    "sequence": 1,
    "title": "A stolen password opens a customer account",
    "description": "An attacker signs in to the web shop as the customer.",
    "affected_element_ids": ["flow:entity:customer>process:web-shop>sign-in"],
    "verb": "use-credential",
    "attacker_position": "outside",
    "quotes": [
        {"text": "sign in to the web shop with a password", "source_label": LABEL}
    ],
    "severity": {
        "likelihood": "medium",
        "impact": "high",
        "justification": "A password is the one control the note names.",
    },
    "mitigations": [{"summary": "Ask for a second factor"}],
}
RULING = {"id": "S-01", "verdict": {}, "confidence": "high"}

#: What each model node answers. Each other lane drafts nothing.
ANSWERS: dict[str, dict[str, Any]] = {
    graph.EXTRACT_NODE: EXTRACTED,
    graph.REPAIR_NODE: REPAIRED,
    SPOOFING: {"claims": [DRAFT]},
    STRIDE.node(CRITIC_ROLE): {"claims": [RULING]},
}


class ScriptedModel(BaseLlm):
    """A model that answers with a fixed text and calls nobody."""

    reply: str = json.dumps({"claims": []})

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        part = types.Part(text=self.reply)
        # The graph library warns on stderr about an answer with no usage.
        yield LlmResponse(
            content=types.Content(role="model", parts=[part]),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=0, candidates_token_count=0
            ),
        )


def scripted_pipeline() -> graph.Pipeline:
    """The graph of this repository's configuration, on scripted models."""
    pipeline = Deployment.from_env(SETTINGS).pipeline(
        ["stride"], resolve_model=lambda node: ScriptedModel(model=f"scripted/{node}")
    )
    for node, agent in pipeline.model_agents().items():
        if node in ANSWERS:
            agent.model = ScriptedModel(
                model="scripted", reply=json.dumps(ANSWERS[node])
            )
    return pipeline


# --- The trace ---------------------------------------------------------------

#: Who owns each stage: the function of a stage that code decides, or the prompt
#: of a stage that a model answers. The graph library joins the lanes.
OWNERS: Mapping[str, Callable[..., Any] | str] = {
    graph.EXTRACT_NODE: "prompts/extract.md",
    graph.VALIDATE_NODE: graph.validate_extraction,
    graph.REPAIR_NODE: "prompts/repair.md",
    graph.REVALIDATE_NODE: graph.validate_extraction,
    graph.PREPARE_NODE: graph.prepare_analysis,
    LANES: "prompts/analyze.md",
    STRIDE.node(JOIN_ROLE): "the graph library",
    STRIDE.node(MERGE_ROLE): graph.merge_drafts,
    STRIDE.node(CRITIC_ROLE): "prompts/critic.md",
    STRIDE.node(ROUTER_ROLE): graph.route_review,
    STRIDE.node(RECRITIC_ROLE): "prompts/recritic.md",
    STRIDE.node(REREVIEW_ROLE): graph.route_review,
    graph.ASSEMBLE_NODE: graph.assemble_report,
}


def gave(run: GraphRun) -> dict[str, str]:
    """What the stages gave, each one read from the state that the run left."""
    state = run.final_state

    def sign_in(model: dict[str, Any]) -> str:
        return f"the sign-in flow goes to {model['data_flows'][0]['destination']}"

    first = sign_in(STATE_FIRST_PASS.required(state))
    # Absent where the gate passes the first answer.
    refused = state.get(STATE_VALIDATION_ISSUES)
    issues = graph.rejection_issues(refused) if refused else []
    proposed = sum(
        len(batch["claims"]) for batch in run.proposals_of("stride").values()
    )
    drafts = STRIDE.parked(PARKED_DRAFTS).required(state)
    return {
        graph.EXTRACT_NODE: first,
        graph.VALIDATE_NODE: "; ".join(issue.message for issue in issues) or first,
        graph.REPAIR_NODE: sign_in(STATE_EXTRACTED_MODEL.required(state)),
        graph.REVALIDATE_NODE: sign_in(STATE_VALID_MODEL.required(state)),
        graph.PREPARE_NODE: "the STRIDE precondition is "
        + STRIDE.parked(PARKED_PRECONDITION).required(state),
        LANES: f"proposals: {proposed}",
        STRIDE.node(MERGE_ROLE): "drafts: "
        + ", ".join(draft["id"] for draft in drafts),
    }


def print_trace(run: GraphRun) -> None:
    """Each stage that ran, in order. The parallel lanes share one line."""
    lanes = {lane.node_name for lane in STRIDE.lanes}
    ran = [LANES if entry.node in lanes else entry.node for entry in run.node_runs]
    results = gave(run)
    for stage in dict.fromkeys(ran):
        owner = OWNERS[stage]
        place = (
            owner if isinstance(owner, str) else f"{owner.__module__}.{owner.__name__}"
        )
        count = f" ({ran.count(stage)} lanes)" if stage == LANES else ""
        print(f"{stage}{count}: {place}")
        if stage in results:
            print(f"    {results[stage]}")


def print_report(report: Report) -> None:
    (flow,) = report.system_model.data_flows
    (block,) = report.analyses
    print(f"\nReport: the sign-in flow goes to {flow.destination}")
    for claim in block.claims:
        print(f"{claim.id} [{claim.verdict.status}] {claim.title}")


async def main() -> None:
    print("The model answers are scripted. They say nothing about a live model.\n")
    pipeline = scripted_pipeline()
    sources = [Source.description(TEXT, label=LABEL)]
    started = datetime.now(UTC)
    run = await GraphExecutor(pipeline, app_name="walkthrough").run(
        sources,
        user_id="walkthrough",
        extra_state=STATE_FRAMEWORK_OPTIONS.entry({"stride": {}}),
    )
    report = run.report(
        job=Job(
            id="walkthrough",
            created_at=started,
            completed_at=datetime.now(UTC),
            frameworks=[FrameworkSelection(name="stride")],
        ),
        input_ref=InputRef.of(system_name="Web shop", sources=sources),
        pipeline=pipeline,
    )
    if isinstance(report, graph.Rejected):
        raise SystemExit(f"rejected: {[issue.message for issue in report.issues]}")
    print_trace(run)
    print_report(report)


if __name__ == "__main__":
    asyncio.run(main())
