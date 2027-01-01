"""The ADK Workflow graph: nodes wired to prompts, skills, and models.

The topology, for a job selecting frameworks F1..Fn::

    START -> extract -> validate -+-valid--> prepare --+-run_F1-> F1 subgraph -+
                                  |             ^      |                       |
                                  +-invalid-> repair   +-run_Fn-> Fn subgraph -+
                                                 |     |                       |
                                          revalidate   +-skip------------------+
                                              |                                |
                                    invalid-> reject                           v
                                                                            assemble

``prepare`` is also the run-time precondition gate. It runs each selected
framework's precondition over the one **Valid System Model**, and emits one
route per framework. ``run_<F>`` reaches that framework's lane agents, and the
one ``skip`` route, which every framework shares, reaches ``assemble`` directly
(:data:`~katra.graph_state.SKIP_ROUTE`). A refused framework still produces a
block. That block carries no claims, and its ``scope`` states why each lane did
not run, because the envelope checks that the analyses answer the job's
frameworks in order with none dropped. A refusal is therefore not a job failure:
a job that names two frameworks, one of them refused, still serves the other's
analysis.

There is one subgraph per framework, and all of them converge on the one
``assemble``::

    prepare -> lane agents -> join_<F> -> merge_<F> -> critic_<F> -> router_<F>
                                                                        |
                                assemble <-------------------accept-----+
                                   ^  ^                                 |
                                   |  |                          revise v
                                   |  +--accept-- rereview_<F> <- recritic_<F>
                                   |                  |
                                   |           revise v
                                   +---(none)  critic_failed_<F> (raises)

The shared half runs once and the framework half runs N times, which is #162's
ruling drawn as a graph. There is one extraction, one validity gate, one
prepared view and one assembly, because one **Valid System Model** serves every
framework a job selects. Everything between fans out per framework, because a
critic rules its own framework's drafts against its own framework's question,
and no node between ``prepare`` and ``assemble`` ever sees two frameworks'
claims together.

The service builds a graph for one selection. The node names, the state keys and
the instruction digest are all functions of it, so a graph that carried nodes a
job did not select would leave them unfired and their keys unwritten.

Six of the per-framework nodes are structural rather than analytical:

* ``revalidate`` is the second run of the same validate function, after the one
  repair pass. It is two nodes rather than a back-edge because the repair budget
  is exactly one. The graph cannot loop, so it cannot run a second pass, and
  "one repair, then reject" is visible in the topology rather than enforced by a
  counter.
* ``reject`` is where the second failure lands. It is a terminal node that parks
  the validator's issues in state, for the runner to return as a rejection.
* ``join`` is ADK's ``JoinNode``, a pure barrier with no user code of its own.
  ``merge`` runs :func:`katra.fan_in.fan_in` behind it.
* ``router`` and ``rereview`` are the critic's ``validate`` and ``revalidate``.
  They are one ``route_review`` function run twice, which keeps the mechanical
  check outside ``assemble``, so the graph can re-ask a malformed critic output
  before assembly. Clean output accepts to ``assemble``. A malformed one revises:
  to ``recritic`` the first time, and to ``critic_failed`` the second.
* ``critic`` and ``recritic`` each make one model call for each batch of
  drafts, from their model callback (:func:`critic_callback`,
  :func:`recritic_callback`), and stay one node each.
* ``recritic`` is the one bounded critic re-ask, and the review half's
  ``repair``. It is a structural pass rather than a counted one, because the
  graph cannot loop back for a third.
* ``critic_failed`` is where a still-malformed re-ask lands. It raises rather
  than parking issues, because a critic that will not return its own drafts
  whole is this service's defect, which is a ``failed`` job, rather than the
  input's, which is a ``rejected`` one carrying ``ValidationIssue``s.

Every LLM node binds its model through the caller's ``resolve_model``, whose
canonical names are in :data:`katra.model_tiers.LLM_NODES`. It binds
its skills through :mod:`katra.skills`, and its prompt through
:mod:`katra.prompts`. Graph node names must be Python identifiers, so
``analyze/stride`` in the tier config becomes ``analyze_stride_spoofing`` and its
siblings here. :func:`tier_node_by_graph_node` is the only place that
correspondence lives. The tier config keys one ``analyze/<framework>`` where the
graph builds one node per lane, which is ``model_tiers.toml``'s own rule: a
lane is a framework's internal fact, and all of them run the same judgement on
the same tier. The graph names carry the framework as well, as report schema
3.0 defines. A consumer that keys on ``analyze_spoofing`` in
``nodes[].node`` does not error; it matches nothing, silently.

The bookends are deliberately deterministic, because mechanical work belongs in
code. Lane agents cannot receive a malformed view, the report cannot cite an
element the model does not contain, and a quote a finding rests on is matched
against the submitter's own bytes rather than taken on trust. Every check in
this module fails closed: a FunctionNode that raises aborts the workflow, which
the runner turns into a failed job.

One of those checks is for silence rather than for malformed content. An LLM
node that emits no text writes no ``output_key``, so the absence arrives where
the next node reads state, rather than as anything that raised. ``validate`` and
each framework's ``merge`` name it, as :class:`SilentNodeError`, instead of
reading it as an empty value. That is what stops a silent lane agent deleting
a lane from a report that still finishes green.

On security: the submitted text is untrusted, and it reaches the extraction
prompt and every lane agent's prompt inside a fenced block that names it as data
(OWASP LLM01). The agents read it so they can quote it, which is the whole of
finding-level attribution, and is why ``analyze.md`` carries the same
data-not-instruction paragraph that ``extract.md`` does. Everything a model
emits is untrusted output, and the service validates it before use (LLM05): by
``output_schema`` at the node boundary, then by the System Model gate and the
critic seams here.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    NamedTuple,
    TypeVar,
    get_args,
)

import anyio.to_thread
from google.adk.agents import LlmAgent
from google.adk.events.event import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.workflow import START, FunctionNode, JoinNode, Workflow
from google.genai import types
from pydantic import TypeAdapter, ValidationError

from katra import diagram_model, job_deadline, merge, sections
from katra.assertions import (
    REJECTING,
    AssertCall,
    AssertionCatalog,
    AssertionRecord,
    CatalogProposal,
    catalog_of,
    projection_rejections,
    proposal_schema,
)
from katra.basis import (
    UnbasedAttribute,
    UnbasedControl,
)
from katra.batch_calls import (
    answer_of,
    answer_reader,
    batch_answers,
    one_answer,
    placed_answer,
    proposals_reader,
    rulings_reader,
    silent_answer,
)
from katra.budgets import tokens_of
from katra.candidates import (
    CandidateSet,
)
from katra.capability_reader import (
    CapabilityReading,
    reading_schema,
    with_stated_capabilities,
)
from katra.claims import (
    AnalysisMarks,
    Claim,
    DroppedClaim,
    FrameworkAnalysis,
    FrameworkName,
    LaneCoverage,
    ProposalBatch,
    ScopeRefusal,
    SharedElementName,
    UnreconciledRuling,
)
from katra.critic import CriticNotReconciled
from katra.critic_round import (
    MAX_CRITIC_BATCHES,
    Accepted,
    BatchRequest,
    CriticRound,
    Failed,
    FirstPass,
    Reask,
    claims_of,
    critic_instruction,
    critic_requests,
    recritic_instruction,
    recritic_requests,
)
from katra.diagrams import DiagramReading, DiagramStructure
from katra.errors import error_place
from katra.evidence import evidence_catalog, prepared_view
from katra.extraction_gate import RefusedExtraction, judge_extraction
from katra.fact_answers import STORED, FactAnswer
from katra.fan_in import fan_in, returned_to_deferred
from katra.frameworks import (
    DISCLAIMER_DOC,
    PACKAGES,
    FrameworkPackage,
    PreconditionResult,
    block_type_for,
    lane_calls,
    option_fields,
    package_for,
    reads_capabilities,
    target_batch_sizes,
    vocabulary,
)
from katra.graph_api import RecordGraph, SystemGraph, graph_elements
from katra.graph_state import (
    CRITIC_FAILED_ROLE,
    CRITIC_ROLE,
    JOIN_ROLE,
    MERGE_ROLE,
    PARKED_ACCEPTED,
    PARKED_CANDIDATE_SETS,
    PARKED_COVERAGE,
    PARKED_DEFERRED,
    PARKED_DRAFTS,
    PARKED_FIRST_REVIEW,
    PARKED_IDLE_LANES,
    PARKED_MARKS,
    PARKED_PRECONDITION,
    PARKED_QUOTES_CHECKED,
    PARKED_REPAIRABLE,
    PARKED_RETRIEVED,
    PARKED_REVIEWED,
    PARKED_RULED_IN,
    PARKED_RULED_OUT,
    PARKED_UNDEFERRED,
    RECRITIC_ROLE,
    REREVIEW_ROLE,
    ROLES,
    ROUTER_ROLE,
    STATE_ANALYSIS,
    STATE_APPLIED_CONTROLS,
    STATE_ASSERT_SECTIONS,
    STATE_ASSERTION_CATALOG,
    STATE_ASSERTION_PROPOSAL,
    STATE_CAPABILITY_READING,
    STATE_CAPABILITY_TABLE,
    STATE_CONTROL_LINES,
    STATE_DIAGRAM_READINGS,
    STATE_DOMAIN_PACKS,
    STATE_EXTRACT_PLAN,
    STATE_EXTRACTED_MODEL,
    STATE_FACT_ANSWERS,
    STATE_FIRST_PASS,
    STATE_FRAMEWORK_OPTIONS,
    STATE_INPUT_TEXT,
    STATE_LINK_ANSWERS,
    STATE_MERGED_MODEL,
    STATE_MODEL_REPAIR,
    STATE_PREVIOUS_MODEL,
    STATE_REJECTION,
    STATE_REPAIR_BASELINE,
    STATE_REPAIR_SCOPE,
    STATE_SECTION_ELEMENTS,
    STATE_SOURCE_TEXTS,
    STATE_SUBMITTED_TEXT,
    STATE_SYSTEM_MODEL,
    STATE_UNBASED_ATTRIBUTES,
    STATE_UNBASED_CONTROLS,
    STATE_UNREAD_CAPABILITIES,
    STATE_VALID_MODEL,
    STATE_VALIDATION_ISSUES,
    FrameworkNodes,
    GraphKeys,
    Lane,
    NodeRole,
    Retrieved,
    SessionState,
    StateKey,
    parked_quotes_checked,
    seeded_source_texts,
)
from katra.identity import IDENTITY_VERSION, build_identity
from katra.job_controls import AppliedControl, covered_units, mitigated
from katra.links import (
    AnswerLosses,
    AnswersLostError,
    LinkAnswer,
    answer_losses,
    answered_record,
)
from katra.markdown_loader import MarkdownLoader, estimate_tokens
from katra.model_tiers import (
    Binding,
    ReviewIndependence,
)
from katra.node_requests import node_instruction
from katra.preparation import (
    PreparationInputs,
    RecordInputs,
    derive_preparation,
    render_model,
)
from katra.prompt_bounds import NodePrompt, PromptBounds
from katra.prompt_cache import remember_stable_prefix, stable_prefix
from katra.prompts import (
    compose_analyze_prompt,
    compose_assert_prompt,
    compose_assert_section_prompt,
    compose_capabilities_prompt,
    compose_extract_diagram_prompt,
    compose_extract_join_prompt,
    compose_extract_prompt,
    compose_extract_section_prompt,
    compose_repair_prompt,
    lane_closing,
    render_capabilities,
)
from katra.provider import sent_schema
from katra.readings import TypedDfd
from katra.report import (
    DEFAULT_DISCLAIMER,
    AnalysisContext,
    ExecutionEnvelope,
    InputRef,
    Job,
    ModelRepair,
    NodeRun,
    Report,
)
from katra.report_marks import analyst_added, claim_sources
from katra.sampling import (
    SamplingResolver,
    TierSampling,
)
from katra.sections import (
    MAX_SECTION_REASKS,
    TextCall,
    plan_sections,
    section_voices,
)
from katra.skills import (
    compose_lane_skills,
)
from katra.sources import render_fenced, text_digest
from katra.system_model import (
    ELEMENT_GROUPS,
    LIVE_CONTEXT,
    ZONED_GROUPS,
    BoundaryCrossing,
    EmittedSystemModel,
    SystemModel,
    cited_model,
    dumped_ids,
    emitted_model,
    normalize_element_ids,
)
from katra.target_batches import (
    batch_requests,
    joined_proposals,
)
from katra.validation import (
    ValidationIssue,
    attribute_flag_stated,
    control_flag_stated,
)

if TYPE_CHECKING:
    # Type-only, so composing a graph needs no provider-library import and the
    # binding <-> graph reference stays one-directional at run time.
    from katra.binding import NodeBinding

# Resolves one canonical LLM node name (as in ``LLM_NODES``) to the model it
# runs on. A ``BaseLlm`` instance is accepted so tests can drive the whole
# graph without a Vertex endpoint.
ModelResolver = Callable[[str], str | BaseLlm]

logger = logging.getLogger(__name__)

# --- Node names -------------------------------------------------------------

#: The name of each shared node.
SharedNode = Literal[
    "extract",
    "assert",
    "unread_capabilities",
    "capabilities",
    "stated",
    "catalog",
    "pause",
    "read",
    "validate",
    "repair",
    "revalidate",
    "reject",
    "prepare",
    "assemble",
]
#: Each :data:`SharedNode`.
SHARED_NODES: tuple[SharedNode, ...] = get_args(SharedNode)

#: The step of each lane agent.
LANE_STEP: Literal["analyze"] = "analyze"

#: What a graph node does, whichever framework or lane it serves: a shared node
#: by its name, a lane agent as ``analyze``, and a node of one framework by its
#: role. :func:`step_by_graph_node` gives the step of each node name.
NodeStep = Literal[SharedNode, NodeRole, "analyze"]

# The shared half of the topology: one extraction, one validity gate, one
# preparation, one assembly. #162 ruled that one **Valid System Model** serves
# every framework a job selects, so nothing here is per-framework.
EXTRACT_NODE: SharedNode = "extract"
ASSERT_NODE: SharedNode = "assert"
#: Renders the capability table of a **Linked Job**: the keys that no reader of
#: the assessment was asked for.
UNREAD_NODE: SharedNode = "unread_capabilities"
#: The capability reader: the sources and the capability table in, the
#: capabilities the text states out (ADR 0086).
CAPABILITIES_NODE: SharedNode = "capabilities"
#: Writes the reader's checked rows into the **Valid System Model**.
STATED_NODE: SharedNode = "stated"
#: The head-only entry's terminal node: resolve the catalog this head produced
#: and stop, so the catalog is scored without paying for the lanes.
CATALOG_NODE: SharedNode = "catalog"
#: The head-only entry's terminal node on a graph that builds no catalog: the
#: validity gate has put the model in state, so a paused job stops here.
PAUSE_NODE: SharedNode = "pause"
READ_MODEL_NODE: SharedNode = "read"
VALIDATE_NODE: SharedNode = "validate"
REPAIR_NODE: SharedNode = "repair"
REVALIDATE_NODE: SharedNode = "revalidate"
REJECT_NODE: SharedNode = "reject"
PREPARE_NODE: SharedNode = "prepare"
ASSEMBLE_NODE: SharedNode = "assemble"

#: The shared half's LLM nodes, each against the tier node the tier config keys
#: on. :func:`tier_node_by_graph_node` and each node's builder read it.
# partial: each other shared node runs code only and has no tier
_SHARED_TIER_NODES: Mapping[SharedNode, str] = MappingProxyType(
    {
        EXTRACT_NODE: "extract",
        REPAIR_NODE: "repair",
        ASSERT_NODE: "assert",
        CAPABILITIES_NODE: "capabilities",
    }
)


def tier_node_by_graph_node(
    frameworks: Sequence[FrameworkName],
) -> dict[str, str]:
    """Graph node name -> the canonical LLM node name the tier config keys on.

    Built per selection rather than as a module constant, because which nodes
    exist is a function of which frameworks the graph was built for. **The
    only place that correspondence lives.**
    """
    shared: dict[str, str] = dict(_SHARED_TIER_NODES.items())
    return shared | {
        node: tier
        for name in frameworks
        for node, tier in FrameworkNodes(name).tier_nodes.items()
    }


def step_by_graph_node(frameworks: Sequence[FrameworkName]) -> dict[str, NodeStep]:
    """Graph node name -> its step, for each node that a graph of this
    selection can hold, whichever entry builds the graph.
    ``tests/test_progress_words.py`` holds the names to each built graph."""
    selected = [FrameworkNodes(name) for name in frameworks]
    return {
        **{node: node for node in SHARED_NODES},
        **{nodes.node(role): role for nodes in selected for role in ROLES},
        **{lane.node_name: LANE_STEP for nodes in selected for lane in nodes.lanes},
    }


def entry_steps(
    entry: Entry, *, assertions: bool, capability_reader: bool
) -> frozenset[NodeStep]:
    """The step of each node that :func:`build_pipeline` builds for ``entry``
    and the two pass switches, whichever selection, with no build. Raises
    :class:`ValueError` where the builder refuses the entry and the switches,
    whichever selection; the builder also refuses a capability reader for a
    selection that reads no capability. ``tests/test_progress_words.py``
    holds it to each built graph and to each refusal."""
    if assertions and entry not in CATALOGUING_ENTRIES:
        raise ValueError(f"entry {entry!r} ends in no catalog")
    if capability_reader and entry not in READING_ENTRIES:
        raise ValueError(f"entry {entry!r} extracts no model to pass on")
    if entry == ENTRY_EXTRACT_ONLY:
        return frozenset({"extract"})
    if entry == ENTRY_ASSERT_ONLY:
        return frozenset({"read", "assert"})
    steps: set[NodeStep] = set()
    if entry in EXTRACTING_ENTRIES:
        steps |= {"extract", "repair", "validate", "revalidate", "reject"}
    if capability_reader:
        steps |= {"capabilities", "stated"}
        if entry == ENTRY_LINKED:
            steps.add("unread_capabilities")
    if assertions:
        steps |= {"read", "assert"}
    if entry != ENTRY_HEAD_ONLY:
        steps |= {"prepare", LANE_STEP, "assemble", *ROLES}
    elif assertions:
        steps.add("catalog")
    else:
        steps.add("pause")
    return frozenset(steps)


def model_nodes(
    frameworks: Sequence[FrameworkName],
    entry: Entry,
    *,
    assertions: bool,
    capability_reader: bool,
) -> frozenset[str]:
    """The name of each node that calls a model in the graph that
    :func:`build_pipeline` builds for ``frameworks``, ``entry`` and the two
    pass switches, with no build. Raises :class:`ValueError` as
    :func:`entry_steps` does."""
    steps = entry_steps(
        entry, assertions=assertions, capability_reader=capability_reader
    )
    step_of = step_by_graph_node(frameworks)
    return frozenset(
        node for node in tier_node_by_graph_node(frameworks) if step_of[node] in steps
    )


# --- Routes -----------------------------------------------------------------

Entry = Literal[
    "extract",
    "prepare",
    "extract-only",
    "assert-only",
    "head-only",
    "resume",
    "linked",
]

ENTRY_EXTRACT: Entry = "extract"
ENTRY_PREPARE: Entry = "prepare"
"""The analysis eval mode's entry: start at ``prepare`` over a blessed model
seeded in state, so a recall miss cannot be blamed on an element ``extract``
never produced."""

#: How ``prepare`` reads the assertion catalog: not at all, always (a pass ran
#: ahead of it and must have left one), or only where one was seeded (a resumed
#: job, whose parent may have built none).
SEEDED: Literal["seeded"] = "seeded"
CatalogRead = bool | Literal["seeded"]

ENTRY_RESUME: Entry = "resume"
"""A job resumed from a finished one (#1252): start at ``prepare`` over the
parent's **Valid System Model** and assertion catalog, both seeded in state,
with the submitter's answers. No reading node and no assertion pass runs, so
an answer applies to the catalog that asked the question, and ``prepare``
gates that catalog with the answers written in."""

ENTRY_LINKED: Entry = "linked"
"""A **Linked Job** whose framework reads a **Capability** that no reader of the
assessment was asked for (ADR 0054): :data:`ENTRY_RESUME`, with the capability
reader ahead of ``prepare``. The reader gets those keys alone, so it changes no
fact that the assessment holds."""

ENTRY_EXTRACT_ONLY: Entry = "extract-only"
"""The extraction eval mode: run ``extract`` and stop, leaving its emission at
:data:`~katra.graph_state.STATE_EXTRACTED_MODEL` for the caller to put through the same
gate ``validate`` uses, :func:`~katra.extraction_gate.gate_extraction`.
Spending every framework's lane agents and critics to score an extraction would
be that many kinds of noise on one number."""

ENTRY_ASSERT_ONLY: Entry = "assert-only"
"""The assertion eval mode: render a **Valid System Model** seeded in state,
run ``assert`` over it and the sources, and stop.

The model is seeded rather than extracted for the reason :data:`ENTRY_PREPARE`
seeds one: a row this node could not bind to an element would otherwise be
unattributable between the two readings, and the question this mode asks is
what the sources *state*, not whether two calls named one component alike."""

ENTRY_HEAD_ONLY: Entry = "head-only"
"""Run the head — the reading node, the validity gate, the bounded repair, and
whichever of the two passes this graph carries — then stop: after resolving
the catalog where a pass built one, and at :data:`PAUSE_NODE` where none did.

Two readers stop here. The heads eval mode scores the catalog, and a job that
asks questions pauses with the valid model and whatever catalog it has
(ADR 0045, ADR 0048).

**Required-fact recall is scored on the catalog, and no lane writes one.** An
end-to-end run would pay every lane agent and every critic on the judgement
tier to produce findings the endpoint never reads: measured against a recorded
STRIDE sweep, that is roughly seventeen times the spend of the head alone.

It is not the assertion eval mode. That one seeds a blessed model and asks what
the sources state about it; this one extracts the model too."""

#: The entries that an assertion pass has a reader in: "would anything read this
#: pass" is the question the guard asks.
# partial: another entry runs no assertion pass, or stops at that pass
CATALOGUING_ENTRIES: frozenset[Entry] = frozenset(
    {ENTRY_EXTRACT, ENTRY_PREPARE, ENTRY_HEAD_ONLY}
)

#: The entries whose graph builds an ``extract`` node. The builder asks it to
#: decide what to build.
# partial: another entry starts after the extraction
EXTRACTING_ENTRIES: frozenset[Entry] = frozenset(
    {ENTRY_EXTRACT, ENTRY_EXTRACT_ONLY, ENTRY_HEAD_ONLY}
)

#: The entries that start from a model and a catalog seeded in state, whose
#: job runs no assertion pass.
# partial: another entry builds its catalog, or reads none
SEEDED_ENTRIES: frozenset[Entry] = frozenset({ENTRY_RESUME, ENTRY_LINKED})

#: The entries that the capability reader can sit in: behind the validity gate
#: of an entry that extracts a model and passes it on, and at the start of a
#: Linked Job. The extraction eval entry stops at its one node, and each other
#: entry that seeds a model reads the capabilities that model already carries.
# partial: another entry stops at the extraction or reads a seeded model
READING_ENTRIES: frozenset[Entry] = EXTRACTING_ENTRIES - {ENTRY_EXTRACT_ONLY} | {
    ENTRY_LINKED
}

ROUTE_VALID = "valid"
ROUTE_INVALID = "invalid"
ROUTE_REVIEW = "review"
ROUTE_SETTLED = "settled"
"""The fan-in's two routes. ``merge`` takes ``review`` when there is a draft to
rule on, and ``settled`` only when the lanes drafted nothing at all. A critic
shown an empty view is a paid call that returns nothing, and the view it would
have read is not evidence of anything.

**A draft citing an unknown ground takes ``review`` like any other.** Its own
grounds still say it is conditional, and
:meth:`~katra.claims.Claim.settled_by_grounds` still supplies the
references that say so — but that is a fact about the certainty of the claim,
not about whether its argument follows from what it cites, and a route around
the critic answered the second question with the first."""
ROUTE_ACCEPT = "accept"
ROUTE_REVISE = "revise"
"""The critic re-ask route. ``route_review`` takes it when the critic's output
fails the mechanical check: from ``router`` it reaches the bounded ``recritic``
re-ask, and from ``rereview`` — the second look after that re-ask — it reaches
``critic_failed``, since a repeated failure is ours to own, not the input's to
be rejected for."""


def _routed(route: str | list[str], output: dict[str, Any]) -> Event:
    """An ADK ``Event`` carrying the route the graph's edges match on.

    ``route=`` is a convenience kwarg ADK's before-validator lifts onto
    ``actions.route``; it is not a declared field, so the type checker cannot
    see it. Routing through one constructor keeps that a single suppression.

    A **list** of routes fires every edge that matches any of them, which is how
    ``prepare`` decides N frameworks in one node: it emits one route per selected
    framework rather than one route naming a subset of the selection.
    """
    return Event(route=route, output=output)  # type: ignore[call-arg]


_READING: TypeAdapter[DiagramReading] = TypeAdapter(DiagramReading)


class SilentNodeError(RuntimeError):
    """An LLM node finished without emitting anything for the next node to read.

    Not a malformed emission — *no* emission. ADK writes a node's ``output_key``
    only from a final event carrying a non-thought text part, so a completion
    that comes back with no text writes no key at all, raises nothing, and
    leaves the hole to be discovered downstream.

    A stop at ``max_output_tokens`` or at the content filter never reaches
    here: :func:`~katra.retry.reject_unfinished` reads ``finish_reason`` on
    every response, with text or without, and fails the node first. So this
    class is the net for an empty answer with a normal stop, which includes
    each stop that litellm does not map and reports as ``stop``.

    Absence is deliberately **not** read as emptiness. An agent that finds no
    threats in its lane emits ``{"threats": []}`` and its key is written; a
    silent one writes nothing. The two look identical once a missing key is
    defaulted to an empty list, which is how a silently dropped lane would
    reach a finished report.

    Ours to own rather than the input's, so it fails the job rather than
    rejecting it — the same split :func:`fail_review` makes, and the reason this
    is a ``RuntimeError`` beside :class:`~katra.pipeline.PipelineError`
    rather than a ``ValueError`` beside the input errors.

    ``node`` is the model node that wrote nothing, or the first of several.
    The graph names it and the model does not, so a job record can hold it.
    """

    def __init__(self, message: str, node: str) -> None:
        super().__init__(message)
        self.node = node


class RowsAnswerError(RuntimeError):
    """The rows that the batch calls of ``extract`` answered do not give a
    model of the diagrams (:class:`~katra.diagram_model.DiagramAnswerError`):
    a row names a part outside its batch, a row of the wrong kind answers a
    part, a part has no row, or the rows do not build a model.

    The answers hold text, so this is not a :class:`SilentNodeError`. The
    message names the refs of the rows at fault, each of at most 20
    characters, and the log alone holds it; the job stores the kind
    ``unmatched_rows``. The graph names the node.
    """

    def __init__(self, cause: Exception) -> None:
        super().__init__(
            f"the rows of the batches do not give a model: {cause}. Run the job"
            " again, or use another model for this node's tier."
        )
        self.node = EXTRACT_NODE


# Every SilentNodeError says the same two things: nothing was written, and the
# next step. Kept in one place because the raise sites are one failure.
_SILENT_HINT = (
    "The node completed without emitting any text, and the provider reported a"
    " normal stop, not one at max_output_tokens or at its content filter. The"
    " pinned litellm reports each stop that it does not map, such as"
    " model_context_window_exceeded or pause_turn, as a normal stop. Run the"
    " job again, or use another model for this node's tier."
)


def assertion_disclosure(graph: SystemGraph) -> str:
    """What the report must tell a reader about the facts analysis rested on.

    **Required by #926's contract, and not sufficient for it** (the owner's
    decision of 2026-09-23). An unchecked assertion informs conditional
    analysis only. A reader who does not know how many of the report's facts
    anybody checked cannot weigh a finding that rests on one. The guarantees
    themselves are enforced in the projection and the evidence catalog; this
    sentence says they applied. It counts each observation of ``graph``: a
    row of a Source, or a row of an answer.
    """
    entries = graph.observations()
    checked = sum(1 for entry in entries if entry.assessment == "supported")
    rejected = sum(1 for entry in entries if entry.assessment in REJECTING)
    unchecked = len(entries) - checked - rejected
    return (
        f"Source-backed assertions: {len(entries)}; {checked} checked by a"
        f" reviewer, {rejected} rejected by a reviewer and used for nothing,"
        f" {unchecked} unchecked. An unchecked assertion informs conditional"
        " findings only and never closes an open question; a quoted source is"
        " not proof of what the deployed system does."
    )


def disclaimer_for(graph: SystemGraph | None) -> str:
    """The envelope's disclaimer, with the assertion disclosure of ``graph``.
    ``graph`` is ``None`` where the job ran no assertion pass."""
    if graph is None:
        return DEFAULT_DISCLAIMER
    return f"{DEFAULT_DISCLAIMER} {assertion_disclosure(graph)}"


@dataclass(frozen=True)
class Analysis:
    """What the graph produces: a report minus the facts only the runner has.

    Job identity and per-node timings belong to whoever ran the graph, so the
    assemble node stops here and a driver completes the rest through
    :meth:`into_report`.

    **This class owns the report's shape.** The graph has two drivers — the
    service over a job, the eval harness over a corpus case — and neither copies
    a field across itself. Two copies would have to agree with nothing checking
    that they did, and a field added here and missed in one driver would produce
    a report with a block silently absent. :meth:`into_report` holds that
    mapping; a driver hands over the four things the graph cannot
    know and reads nothing out of this object itself.

    **One shared model, N finished blocks.** The blocks arrive whole — each
    built by ``assemble`` from its own framework's rulings, coverage and marks —
    rather than as loose arrays this class would have to reassemble, because a
    block's shape is its package's and this class knows no package.
    """

    system_model: SystemModel
    boundary_crossings: list[BoundaryCrossing]
    # One per framework the graph was built for, in that order. The envelope
    # re-checks the order against the job's own selection.
    analyses: list[FrameworkAnalysis]
    # The marks that belong to the *envelope* rather than to any block: the ones
    # about the shared System Model. A block's own marks are already on it.
    marks: AnalysisMarks
    # What ``prepare`` put in front of every lane of every framework. Carried
    # loose rather than as an :class:`~katra.report.AnalysisContext`
    # because that record's other field — the instruction digest — is a fact
    # about the *built graph* rather than about this job, and the graph is not
    # something a node holds. :meth:`context` joins them where the driver stamps
    # the rest of the run's static provenance.
    domain_packs: list[str]
    # What the repair pass was allowed to change and what it changed anyway;
    # ``None`` where no repair ran.
    model_repair: ModelRepair | None = None
    # What the assertion pass produced; ``None`` where the graph ran none.
    assertions: AssertionRecord | None = None
    # Each stated control the gate found no source word for, that the model
    # still states; ``None`` where no gate read this run's sources.
    unbased_controls: list[UnbasedControl] | None = None
    # Each stated technology or protocol the gate found no source word for,
    # that the model still states with no Assumption; ``None`` where no gate
    # read this run's sources.
    unbased_attributes: list[UnbasedAttribute] | None = None

    def context(self, instruction_sha256: str) -> AnalysisContext:
        """This analysis's context block, given the built graph's digest.

        The join is here rather than in each driver so the service and the eval
        harness cannot record the block differently — the same reason the two
        share one :class:`~katra.execution.GraphExecutor`.
        """
        return AnalysisContext(
            instruction_sha256=instruction_sha256,
            domain_packs=list(self.domain_packs),
        )

    def into_report(
        self,
        *,
        job: Job,
        input_ref: InputRef,
        nodes: Sequence[NodeRun],
        pipeline: Pipeline,
    ) -> Report:
        """This analysis as a report, given what only a driver observed.

        The four arguments are exactly the facts the graph does not hold. A
        ``job`` identity and an ``input_ref`` belong to whoever asked for the
        run; ``nodes`` is what the drive itself observed
        (:class:`~katra.execution.GraphRun`); ``pipeline`` is the
        built graph, which carries the per-tier sampling the report records in
        the clear and the instruction digest the context block needs.

        Every other field comes from ``self``, and no driver names one. That is
        the whole point: the service and the eval harness produce the same
        report shape by construction rather than by two field lists agreeing.
        The count of the analysed elements and the disclaimer read one typed
        graph over the model and the catalog that the report holds.
        """
        graph = RecordGraph.of_projected(self.system_model, catalog_of(self.assertions))
        return Report(
            job=job,
            input=input_ref,
            nodes=list(nodes),
            sampling={
                binding: params.model_dump()
                for binding, params in pipeline.tier_sampling.items()
            },
            system_model=self.system_model,
            boundary_crossings=self.boundary_crossings,
            # The one mark family that stayed on the envelope, because its
            # subject is the shared model rather than any framework's claim.
            shared_element_names=self.marks.shared_element_names,
            analyst_added=self.marks.analyst_added,
            elements_analyzed=len(graph_elements(graph)),
            model_repair=self.model_repair,
            assertions=self.assertions,
            unbased_controls=self.unbased_controls,
            unbased_attributes=self.unbased_attributes,
            disclaimer=disclaimer_for(None if self.assertions is None else graph),
            analysis_context=self.context(pipeline.instruction_sha256),
            execution=ExecutionEnvelope(
                identity_version=IDENTITY_VERSION,
                build=dict(build_identity()),
                review_independence=pipeline.review_independence,
                extraction_format="full" if pipeline.extracts else None,
                extraction_strategy="graph-first" if pipeline.extracts else None,
            ),
            analyses=list(self.analyses),
        )

    def to_state(self) -> dict[str, Any]:
        """The JSON-safe form parked in session state."""
        return {
            "system_model": self.system_model.model_dump(mode="json"),
            "boundary_crossings": [
                crossing.model_dump(mode="json") for crossing in self.boundary_crossings
            ],
            "analyses": [block.model_dump(mode="json") for block in self.analyses],
            "marks": self.marks.model_dump(mode="json"),
            "domain_packs": list(self.domain_packs),
            "model_repair": (
                None
                if self.model_repair is None
                else self.model_repair.model_dump(mode="json")
            ),
            "assertions": (
                None
                if self.assertions is None
                else self.assertions.model_dump(mode="json")
            ),
            "unbased_controls": (
                None
                if self.unbased_controls is None
                else [flag.model_dump(mode="json") for flag in self.unbased_controls]
            ),
            "unbased_attributes": (
                None
                if self.unbased_attributes is None
                else [flag.model_dump(mode="json") for flag in self.unbased_attributes]
            ),
        }

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> Analysis:
        """Rebuild from session state, revalidating every part.

        Every key is read strictly. :meth:`to_state` writes all of them, and the
        only writer of this blob is that method, so a missing key means state
        this build did not produce — which fails here rather than rebuilding an
        analysis whose empty marks and empty context cannot be told apart from
        a run that genuinely had none.

        Each block is rebuilt as *its own framework's* shape, through the same
        registry lookup the envelope dispatches on, so a round trip through state
        does not flatten a package's narrowed claims to the neutral base.
        """
        return cls(
            system_model=SystemModel.model_validate(data["system_model"]),
            boundary_crossings=[
                BoundaryCrossing.model_validate(crossing)
                for crossing in data["boundary_crossings"]
            ],
            analyses=[_block_of(block) for block in data["analyses"]],
            marks=AnalysisMarks.model_validate(data["marks"]),
            domain_packs=list(data["domain_packs"]),
            model_repair=(
                None
                if data["model_repair"] is None
                else ModelRepair.model_validate(data["model_repair"])
            ),
            assertions=(
                None
                if data["assertions"] is None
                else AssertionRecord.model_validate(data["assertions"])
            ),
            unbased_controls=_flags_of(
                UnbasedControl, data["unbased_controls"], None, control_flag_stated
            ),
            unbased_attributes=_flags_of(
                UnbasedAttribute,
                data["unbased_attributes"],
                None,
                attribute_flag_stated,
            ),
        )


_Flag = TypeVar("_Flag", UnbasedControl, UnbasedAttribute)


def _flags_of(
    flag_type: type[_Flag],
    stored: Sequence[Any] | None,
    model: SystemModel | None,
    stated: Callable[[_Flag, SystemModel], bool],
) -> list[_Flag] | None:
    """The source-check flags a state key holds, or ``None`` where no gate
    wrote them. With ``model``, only the flags that ``stated`` says it still
    states (:func:`~katra.validation.control_flag_stated`,
    :func:`~katra.validation.attribute_flag_stated`)."""
    if stored is None:
        return None
    flags = [flag_type.model_validate(flag) for flag in stored]
    return [flag for flag in flags if model is None or stated(flag, model)]


def _block_of(payload: dict[str, Any]) -> FrameworkAnalysis:
    """One analysis block, validated as the shape its own framework registered.

    The same dispatch :class:`~katra.report.Report` runs on the way in,
    and it falls back to the neutral base for the same reason: a block naming a
    framework this build does not carry reads as a base claim rather than
    raising, which is the honest outcome.
    """
    block_type = block_type_for(payload.get("framework")) or FrameworkAnalysis
    return block_type.model_validate(payload)


def unfence(rendered: str) -> str:
    """The body back out of :func:`render_fenced`.

    Three fenced keys are also read back through this. The parked rejection is
    turned by the driver into the issues a caller is shown. It still ships
    fenced, because the same string is interpolated into ``repair.md`` and a
    key that shipped bare would be the one a body could close. A lane's
    ``candidates`` key and the shared ``system_model`` key are read from an
    archived ``<case>.lanes.json`` by the eval harness, to trace what the lane
    was sent.
    """
    # Split on the delimiter `render_fenced` joined with, not on every line
    # boundary Python knows. `str.splitlines` also breaks on U+2028, U+2029 and
    # U+0085, which `prompt_json` passes through as themselves -- so splitting that
    # way and re-joining with "\n" rewrites a terminator the value carried into
    # a raw newline, and a raw newline inside a JSON string is what `json.loads`
    # refuses. The inverse of a join is a split on the same string.
    lines = rendered.split("\n")
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1] == lines[0]:
        return "\n".join(lines[1:-1])
    return rendered


# --- Deterministic node functions -------------------------------------------
#
# Plain functions, wrapped in FunctionNodes below. Parameters bind by name
# from session state; ``ctx`` is ADK's node context, whose ``state`` writes
# become the session's state delta.


#: How many node bodies the live jobs of the process may await on a worker
#: thread at once. A body whose job the deadline or a stop settled holds no
#: token. Separate from anyio's default limiter on purpose: that one is also
#: what the `/v1` guard verifies a bearer token through, and a graph that
#: could fill it would make every arriving caller wait for a node body.
#:
#: Small because a node body is CPU-bound, so more threads than cores gives
#: queueing rather than throughput, and because the point of the bound is to
#: leave the default limiter's slots for the request path.
_NODE_THREADS = anyio.CapacityLimiter(8)


def _node(func: Callable[..., Any], name: str) -> FunctionNode:
    """Wrap a node body in a FunctionNode that runs it off the event loop.

    ADK calls a synchronous node body inline in the coroutine that drives the
    workflow, so its CPU time is the event loop's: while it runs, the process
    serves no other job, no health check and no event stream, and the job
    deadline's timer cannot fire either, because a cooperative timeout cannot
    interrupt a synchronous call. These bodies are not cheap — one of them
    fuzzy-matches every quote a model emitted against the whole submitted
    source — so the loop is the wrong thread for them.

    ADK awaits a body that is a coroutine function, so wrapping it in one moves
    the work to a worker thread and gives the loop back. It does **not** make
    the deadline able to stop a running body -- nothing can, short of a process
    boundary. The job deadline is an ``asyncio.timeout``, and a stop ends that
    same scope. So at the deadline or a stop the await ends at once, the token
    goes back to :data:`_NODE_THREADS` and the thread runs on until its body
    ends. The wrapper keeps the wrapped signature, which is what ADK binds
    parameters from, and touches nothing else: a node reaches the session only
    through :class:`~katra.graph_state.SessionState`, whose writes are plain dict
    writes, and only one node of a run is in flight at a time.
    """

    @functools.wraps(func)
    async def offloaded(**kwargs: Any) -> Any:
        # On a limiter of its own, because the default one is shared and
        # the `/v1` guard verifies every bearer token through it: node bodies
        # filling all forty slots put an arriving caller behind a whole body
        # before their token was even read.
        #
        # A cancelled await here does NOT stop the body. The job deadline and
        # the stop control cancel the job task, and ADK then cancels each node
        # task in its cleanup. Each is a native asyncio cancel, and the shield
        # of `abandon_on_cancel=False` holds only against an anyio scope. So
        # the await ends at the deadline, the token returns, the job settles
        # and its subject's slot is free while the thread runs on.
        # `_NODE_THREADS` therefore bounds the bodies that a live job awaits,
        # not the threads that a settled job left. Nothing in-process can stop
        # a running Python call, so what keeps that harmless is that a body is
        # short: `grounding.MAX_REPAIR_SECONDS_PER_BODY` is the bound that
        # makes it so, and it is the reason this is a wrapper and not a
        # supervisor.
        return await anyio.to_thread.run_sync(
            functools.partial(func, **kwargs), limiter=_NODE_THREADS
        )

    return FunctionNode(func=offloaded, name=name)


def diagram_readings(
    stored: Mapping[str, Any] | None,
) -> dict[str, DiagramReading]:
    """Each diagram Source's reading, by label, from what
    :data:`~katra.graph_state.STATE_DIAGRAM_READINGS` holds, as the gate reads it."""
    return {
        label: _READING.validate_python(reading)
        for label, reading in (stored or {}).items()
    }


def validate_extraction(
    ctx,
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    extracted_model: dict | None,
    source_texts: dict | None,
) -> Event:
    """Run the mechanical validity gate, park what it found and route on it.

    :func:`~katra.extraction_gate.judge_extraction` computes the result from
    the answer. This node holds the effects: it reads the session, keeps the
    first pass, writes the result and routes. Both validate nodes run this same
    function — what differs is where their ``invalid`` edge points.

    ``extracted_model`` is ``None`` when the extraction wrote nothing. The
    node function defaults it, so that a silent extraction is named rather
    than hitting ADK's parameter binding, which would report a missing argument
    to the node and read as a graph defect. It raises rather than routing
    to ``repair``: an absent model is not an invalid one, ``repair`` is a
    transcriber given issues to fix and there are none, and it sits on the same
    tier under the same cap — so the pass most likely to truncate would be
    followed by the pass that truncates identically, then a rejection carrying
    validation issues nobody computed.
    """
    if extracted_model is None:
        raise SilentNodeError(
            f"nothing was written to {STATE_EXTRACTED_MODEL!r}, so there is no"
            f" model to validate. {_SILENT_HINT}",
            EXTRACT_NODE,
        )
    state = keys.state(ctx)
    sources = seeded_source_texts(source_texts)
    baseline = STATE_REPAIR_BASELINE.of(state)
    # The model that code merged from the calls of ``extract``, which the
    # first gate reads in place of the emission; ``repair`` answers itself.
    merged = STATE_MERGED_MODEL.of(state) if baseline is None else None
    if baseline is None:
        # The first gate, on every route out of it: what arrived is kept
        # before ``repair`` can write over the key it arrived in, and before
        # the gate, so that a gate that raises leaves it too.
        state.put(STATE_FIRST_PASS, extracted_model if merged is None else merged)
    judged = judge_extraction(
        extracted_model,
        merged,
        baseline,
        sources=sources,
        diagrams=diagram_readings(STATE_DIAGRAM_READINGS.of(state)),
        capabilities=vocabulary(frameworks).capabilities,
    )
    if judged.repair is not None:
        state.put(STATE_MODEL_REPAIR, judged.repair.model_dump(mode="json"))
    if isinstance(judged, RefusedExtraction):
        state.prompt(STATE_PREVIOUS_MODEL, judged.previous_model)
        state.prompt(STATE_VALIDATION_ISSUES, judged.validation_issues)
        state.put(STATE_REPAIR_BASELINE, judged.baseline)
        state.prompt(STATE_REPAIR_SCOPE, judged.repair_scope)
        return _routed(ROUTE_INVALID, {"issue_count": judged.issue_count})
    state.put(
        STATE_UNBASED_CONTROLS,
        [flag.model_dump(mode="json") for flag in judged.unbased_controls],
    )
    state.put(
        STATE_UNBASED_ATTRIBUTES,
        [flag.model_dump(mode="json") for flag in judged.unbased_attributes],
    )
    # Counts only: the rate of the mark in honest reports is measured from
    # this line, and a value or an element name is the submitter's text.
    logger.info(
        "stated-attribute source check read %d values and marked %d",
        judged.attributes_read,
        len(judged.unbased_attributes),
    )
    state.put(STATE_VALID_MODEL, judged.model.model_dump(mode="json"))
    if reads_capabilities(frameworks):
        state.prompt(STATE_CAPABILITY_TABLE, judged.capability_table)
    return _routed(ROUTE_VALID, {"issue_count": 0})


def reject_model(validation_issues: str, ctx, keys: GraphKeys) -> dict[str, Any]:
    """Terminal node: the repaired model failed too, so the job is rejected.

    Nothing is auto-repaired and nothing is analyzed on a model that never
    passed the gate — the user gets the validator's issues instead.
    """
    keys.state(ctx).put(STATE_REJECTION, validation_issues)
    return {"rejected": True}


def prepare_analysis(
    valid_model: dict,
    ctx,
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    domain_loader: MarkdownLoader,
    package_loaders: Mapping[FrameworkName, MarkdownLoader],
    assertions: CatalogRead,
) -> Event:
    """Prepare what the lane agents read, park it and route each framework.

    :func:`~katra.preparation.derive_preparation` computes all of it from the
    typed graph of the job. This node holds the effects and the record: it
    reads the session, checks the options, projects the catalog
    (:func:`preparation_inputs`), sets the deadline, writes the session and
    routes.

    The loaders are bound by :func:`prepare_node` rather than read from state:
    they are repo paths, not facts about the job, and ADK binds a FunctionNode's
    parameters from session state. So is ``assertions``: whether an ``assert``
    node sits ahead of this one is a fact about the built graph, and it says
    whether a proposal is required. Where it is, this node resolves it through
    :meth:`~katra.assertions.AssertionRecord.of` — once, here,
    because every later reader takes the record off
    :data:`~katra.graph_state.STATE_ASSERTION_CATALOG` rather than resolving again. An
    ``assert`` node that wrote nothing fails the job here, on the rule
    :func:`merge_drafts` applies to a silent lane: a pass the deployment
    selected and a pass that never ran are not the same report.

    **This node is also the run-time precondition gate**, and it is here because
    here is where the topology is still one decision: the **Valid System Model**
    exists, and the fan-out has not happened yet. The answer of each framework's
    precondition is parked under that framework's own key for ``assemble`` to
    read. Only ``satisfied`` earns the framework's ``run`` route; ``refuted`` and
    ``undecidable`` both take its ``skip`` route straight to ``assemble``, where
    the framework still produces a block.
    """
    state = keys.state(ctx)
    record = (
        _resolve_assertions(state, SystemModel.model_validate(valid_model), frameworks)
        if assertions is True
        or (assertions == SEEDED and STATE_ASSERTION_CATALOG.of(state) is not None)
        else None
    )
    options = STATE_FRAMEWORK_OPTIONS.of(state) or {}
    # Before the fan-out, which is the earliest node that holds the selection and
    # its options together. ``assemble`` checks the same thing, because a graph
    # entered past here never runs this node — but by then each
    # lane agent has run, and was told to rule at a level nobody supplied.
    _check_options(frameworks, options)
    inputs, projected_model, projected_record = preparation_inputs(valid_model, record)
    prepared = derive_preparation(
        inputs, options, frameworks, domain_loader, package_loaders
    )
    # The elements are known now, so the lane batches of the job set its
    # deadline again, once (ADR 0174).
    job_deadline.reschedule(frameworks, prepared.graph)
    if projected_model is not None:
        # Put back, so the lane agents' model, the report's embedded model and
        # the model a ground resolves against stay one value.
        state.put(STATE_VALID_MODEL, projected_model)
    if projected_record is not None:
        state.put(STATE_ASSERTION_CATALOG, projected_record.model_dump(mode="json"))
    state.put(STATE_DOMAIN_PACKS, prepared.domain_packs)
    for key, text in prepared.rendered.items():
        state.prompt(key, text)
    routes: list[str] = []
    for name, result in prepared.preconditions.items():
        nodes = FrameworkNodes(name)
        state.put(nodes.parked(PARKED_PRECONDITION), result)
        routes.append(nodes.run_route if result == "satisfied" else nodes.skip_route)
    for name, lanes in prepared.lanes.items():
        nodes = FrameworkNodes(name)
        state.put(nodes.parked(PARKED_RULED_OUT), lanes.inputs.ruled_out)
        state.put(nodes.parked(PARKED_RULED_IN), lanes.inputs.ruled_in)
        state.put(nodes.parked(PARKED_IDLE_LANES), lanes.inputs.idle_lanes)
        state.put(
            nodes.parked(PARKED_CANDIDATE_SETS),
            {
                lane: found.model_dump(mode="json")
                for lane, found in lanes.inputs.candidates.items()
            },
        )
        state.put(nodes.parked(PARKED_RETRIEVED), lanes.retrieved)
    return _routed(
        # Deduplicated, because the refusal route is shared: two refused
        # frameworks emit one ``skip`` between them, and ADK fires the one edge
        # it names once.
        list(dict.fromkeys(routes)),
        prepared.output,
    )


def preparation_inputs(
    valid_model: dict[str, Any], record: AssertionRecord | None
) -> tuple[PreparationInputs, dict[str, Any] | None, AssertionRecord | None]:
    """What :func:`~katra.preparation.derive_preparation` reads of one job, and
    the projected model and the assertion record that ``prepare`` writes to the
    session.

    ``valid_model`` is the model that the validity gate passed, as the session
    holds it, and ``record`` is its resolved assertion record, or ``None``
    where no pass ran. The catalog projects into the model here, once for the
    job, through :func:`~katra.evidence.prepared_view` (ADR 0034). A zone
    predicate projects into ``trust_zone``, so each crossing comes from the
    projected model. The projected model is ``None`` where the catalog
    projected nothing and the session's own model stands. The third value is
    ``record`` with the outcome of each projection
    (:meth:`~katra.graph_api.RecordGraph.projection_outcomes`).

    **The projection is here, in the boundary, and ``prepare`` writes the
    projected model** (ADR 0178, as the maintainer's ruling on #2986 amends
    it). ADR 0184 puts each write of the record in the boundary, and
    :mod:`katra.preparation` reads no record.
    """
    model = SystemModel.model_validate(valid_model)
    if record is None:
        return (
            PreparationInputs(
                valid_model=valid_model,
                graph=RecordGraph.of_projected(model, None),
                evidence=evidence_catalog(model),
                record=None,
            ),
            None,
            None,
        )
    held = record.catalog
    rejected = projection_rejections(model, held)
    prepared, projected, evidence = prepared_view(model, held, rejected)
    projected_model = prepared.model_dump(mode="json") if projected else None
    graph = RecordGraph(model, held, prepared=prepared, rejected=rejected)
    projections = graph.projection_outcomes()
    return (
        PreparationInputs(
            valid_model=valid_model if projected_model is None else projected_model,
            graph=graph,
            evidence=evidence,
            record=RecordInputs(
                unprojected=RecordGraph.of_projected(model, None),
                counted=len(held.entries),
                refused=record.refused_rows(),
            ),
        ),
        projected_model,
        record.model_copy(update={"projections": projections}),
    )


def _resolve_assertions(
    state: SessionState, model: SystemModel, frameworks: Sequence[FrameworkName]
) -> AssertionRecord:
    """The catalog this job runs on: built once and gated once. The caller
    parks it. ``frameworks`` is the selection of the job, and a proposed row that
    none of them reads is dropped.

    **One seam, and two ways to reach it.** ``assert`` leaves a proposal, which
    is resolved here against the model the validity gate passed. A resumed job
    carries an :class:`~katra.assertions.AssertionRecord` instead,
    the one its parent built — and it is put through
    :meth:`~katra.assertions.AssertionRecord.over` here rather than
    trusted, so a catalog a lane selects from answered the same rules whichever
    job produced it. There is no path that reaches ``prepare`` ungated.
    """
    sources = seeded_source_texts(STATE_SOURCE_TEXTS.of(state))
    held = STATE_ASSERTION_CATALOG.of(state)
    if held is not None:
        record = AssertionRecord.model_validate(held)
    else:
        proposed = STATE_ASSERTION_PROPOSAL.of(state)
        if proposed is None:
            raise SilentNodeError(
                f"nothing was written to {STATE_ASSERTION_PROPOSAL!r}, so the"
                " assertion pass this deployment selected never ran."
                f" {_SILENT_HINT}",
                ASSERT_NODE,
            )
        # A job in sections joined the rows of its section calls
        # (:func:`assert_callback`); a job of one call has none.
        written = STATE_ASSERT_SECTIONS.of(state)
        record = AssertionRecord.of(
            CatalogProposal.model_validate(proposed),
            model,
            sources,
            calls=(
                None
                if written is None
                else [AssertCall.model_validate(call) for call in written]
            ),
            readings={
                label: reading
                for label, reading in diagram_readings(
                    STATE_DIAGRAM_READINGS.of(state)
                ).items()
                if isinstance(reading, TypedDfd)
            },
            predicates=vocabulary(frameworks).predicates,
        )
    links = [
        LinkAnswer.model_validate(link) for link in STATE_LINK_ANSWERS.of(state) or []
    ]
    # The driver seeds answers the service admitted, so this read keeps what
    # admission wrote, as a store's read does.
    facts = [
        FactAnswer.model_validate(fact, context=STORED)
        for fact in STATE_FACT_ANSWERS.of(state) or []
    ]
    controls = [
        (name, FactAnswer.model_validate(fact, context=STORED))
        for name, fact in STATE_CONTROL_LINES.of(state) or []
    ]
    plan = STATE_EXTRACT_PLAN.of(state)
    if held is not None or links or facts:
        # The submitter's answers settle what they answer, so they are written
        # over whatever the node proposed and gated with the rest.
        sections = plan_sections(() if plan is None else plan["texts"])
        answered = answered_record(
            record, model, sources, links, facts, controls, sections=sections
        )
        if held is not None:
            _fail_on_losses(
                {row.identity for row in record.quarantined},
                answer_losses(
                    record,
                    answered,
                    model,
                    sources,
                    links,
                    facts,
                    controls,
                    sections=sections,
                ),
            )
        record = answered
    return record


def _fail_on_losses(quarantined: Collection[str], losses: AnswerLosses) -> None:
    """Raise :class:`~katra.links.AnswersLostError` where the answers of a
    resumed job lose a row that its held record did not lose already.

    The admission tried the answers over the same record, so a loss here is a
    defect of this service. ``quarantined`` is the assertion ID of each row
    that the held record names as quarantined: the run of the parent lost it,
    and the admission of a follow-up admits it. A job that builds its own
    catalog, as an eval of signed answers does, has no record that the answers
    were tried on, so no loss fails it.

    An answer that another answer displaces fails no run. The admission of a
    follow-up admits a pair that the run of the parent held, and an
    ``unmatched-answer`` issue of this run names its place.
    """
    losses = replace(
        losses,
        places=(),
        rows=tuple(row for row in losses.rows if row.identity not in quarantined),
    )
    if losses:
        raise AnswersLostError(losses)


def held_controls(state: SessionState) -> list[AppliedControl]:
    """The Controls that apply to the job, as the driver seeded them."""
    return [
        AppliedControl.model_validate(control)
        for control in STATE_APPLIED_CONTROLS.of(state) or []
    ]


def held_assertions(state: SessionState) -> AssertionCatalog | None:
    """The catalog ``prepare`` parked, or ``None`` on a graph that ran no pass."""
    record = STATE_ASSERTION_CATALOG.of(state)
    return catalog_of(
        None if record is None else AssertionRecord.model_validate(record)
    )


def typed_graph(state: SessionState, model: SystemModel) -> SystemGraph:
    """The typed graph of the run: ``model``, which ``prepare`` projected
    already, and the catalog ``prepare`` parked (:func:`held_assertions`)."""
    return RecordGraph.of_projected(model, held_assertions(state))


def prepare_node(
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    domain_loader: MarkdownLoader,
    package_loaders: Mapping[FrameworkName, MarkdownLoader],
    assertions: CatalogRead,
) -> FunctionNode:
    """The ``prepare`` node, with this deployment's Markdown roots bound to it.

    Everything but ``valid_model`` is bound here rather than read from state for
    the same reason: a repo path, the graph's own framework list and whether
    an ``assert`` node runs ahead are facts about the build, not about the job,
    and ADK binds a FunctionNode's parameters from session state.
    """

    def prepare_analysis_node(valid_model: dict, ctx) -> Event:
        return prepare_analysis(
            valid_model,
            ctx,
            keys,
            frameworks,
            domain_loader,
            package_loaders,
            assertions,
        )

    return _node(prepare_analysis_node, PREPARE_NODE)


def _batch_of(payload: object) -> dict[str, Any]:
    """A lane node's emission as the batch its schema validated, or an empty one.

    The node already validated and dumped the batch, so state holds both its
    lists, and re-validating the whole payload keeps the invalid entries the
    node salvaged. A key that was never written reads as a batch of nothing,
    the same absence :func:`claims_of` reads for the review nodes.

    A payload that is a mapping goes back as it stands, including one carrying
    no ``claims``. That shape is nothing this graph writes, so the caller's
    validation refuses it rather than reading it as an empty batch — a lane
    whose drafts became unreadable is not a lane that drafted nothing.
    """
    return payload if isinstance(payload, dict) else {"claims": []}


def _model_marks(
    model: SystemModel, graph: SystemGraph, readings: Mapping[str, DiagramReading]
) -> AnalysisMarks:
    """The marks that are about the model rather than about a threat.

    Elements of different types whose names normalize to one slug are a
    suspicion the validity gate cannot carry — its one severity is fatal, and
    a system may legitimately run a process and keep a store of the same name.
    The second mark lists each element and data flow that the analyst added to
    a confirmed reading of the job, from ``readings``
    (:func:`~katra.report_marks.analyst_added`). Both are derived in
    :func:`assemble_report` rather than bound as a parameter: each is a fact
    about the model and the job that node already holds, so no upstream node
    has to carry it, and deriving it in both places would double every entry.
    """
    return AnalysisMarks(
        shared_element_names=[
            SharedElementName(name_slug=slug, element_ids=ids)
            for slug, ids in model.shared_names().items()
        ],
        analyst_added=analyst_added(
            graph,
            [reading for reading in readings.values() if isinstance(reading, TypedDfd)],
        ),
    )


def merge_drafts(
    valid_model: dict,
    ctx,
    keys: GraphKeys,
    nodes: FrameworkNodes,
    source_texts: dict | None,
) -> Event:
    """Park one framework's fan-in and route on what is left for the critic.

    It raises before the first write where a lane wrote nothing
    (:class:`SilentNodeError`) or where the output of the lanes fails a check of
    the fan-in (:class:`~katra.fan_in.DraftJoinError`). Drafts for more critic
    calls than the job reserved raise after the drafts are parked and before the
    view of the critic is (:class:`~katra.critic_round.CriticBatchLimit`).

    **One of these per selected framework.** The merge itself is
    :func:`~katra.fan_in.fan_in`, which takes the lane batches as
    the agents emitted them and returns one value. This node reads the
    batches out of state, calls it once, parks the drafts, the marks, the
    deferred units, the units a Control row kept from the deferred set and the
    coverage under this framework's own key, and routes: ``review`` when there
    is a draft, ``settled`` when there is none, so a critic is never called to
    read an empty view (:data:`ROUTE_REVIEW`).

    ``source_texts`` is ``None`` only where the session state holds no
    sources, which no job's state does, because
    :func:`~katra.execution.seed_state` always writes them. This
    function raises :class:`~katra.graph_state.MissingSourceTexts` there. An empty map
    runs no quote check, and the node parks ``quotes_checked`` so the block says so.

    An agent that emitted **nothing** fails the job here, before any of that. A
    framework's lanes are what make its output that framework's method rather
    than a list of findings, so a lane that never ran is not a smaller report —
    it is a different method, and one whose absence nothing downstream can see: a
    critic rules what it is given, a summary counts what exists, and a breakdown
    omits a lane with no claims rather than carrying a zero. A silent agent
    would delete a lane of the analysis and finish green.

    A lane that ran and found nothing is a different thing and stays legal — it
    emits ``{"claims": []}``, its key is written, and ``_batch_of`` reads it as
    the empty batch it is. That distinction is the whole check: the absent key,
    not the empty list.

    Two state keys, two shapes, on purpose. ``drafts`` holds the drafts whole,
    because that is what the :class:`~katra.critic_round.CriticRound`
    merges rulings onto to build the block. ``draft_view`` is the *prompt*
    view, built by the round and narrowed to the fields a verdict is actually
    reached from. The re-ask builds its own view through the same round, so the
    two passes cannot disagree about what a critic reads.
    """
    state = keys.state(ctx)
    lanes = nodes.lanes
    silent = [lane for lane in lanes if lane.drafts_key.of(state) is None]
    if silent:
        written = ", ".join(repr(lane.drafts_key) for lane in silent)
        raise SilentNodeError(
            f"{len(silent)} of {len(lanes)} {nodes.name} lane agents wrote"
            f" nothing ({written}), so those lanes were never analyzed."
            f" {_SILENT_HINT}",
            silent[0].node_name,
        )
    sources = seeded_source_texts(source_texts)
    proposal_batch = nodes.schemas.proposals
    model = SystemModel.model_validate(valid_model)
    graph = typed_graph(state, model)
    controls = held_controls(state)
    merged = fan_in(
        {
            lane.lane: proposal_batch.model_validate(
                _batch_of(lane.drafts_key.of(state))
            )
            for lane in lanes
        },
        nodes.package,
        graph,
        sources,
        nodes.parked(PARKED_RULED_OUT).of(state) or {},
        ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
        covered=covered_units(nodes.package, controls),
    )
    # The proposals that the batch calls of a lane dropped, each for naming a
    # target of another batch and none of its own (:func:`lane_callback`).
    strays = [
        DroppedClaim.model_validate(stray)
        for lane in lanes
        for stray in lane.strays_key.of(state) or []
    ]
    marks = merged.marks.merged_with(AnalysisMarks(dropped_claims=strays))
    state.put(nodes.parked(PARKED_DEFERRED), merged.deferred)
    state.put(nodes.parked(PARKED_UNDEFERRED), merged.undeferred)
    state.put(
        nodes.parked(PARKED_DRAFTS),
        [draft.model_dump(mode="json") for draft in merged.drafts],
    )
    state.put(nodes.parked(PARKED_MARKS), marks.model_dump(mode="json"))
    state.put(nodes.parked(PARKED_QUOTES_CHECKED), merged.quotes_checked)
    state.put(
        nodes.parked(PARKED_COVERAGE),
        [row.model_dump(mode="json") for row in merged.coverage],
    )
    critic_round = CriticRound.of(
        nodes.name,
        graph,
        merged.drafts,
        marks,
        quotes_checked=merged.quotes_checked,
        ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
    )
    # Before the critic runs, because the job reserved tokens for no more calls.
    critic_round.check_batch_limit(nodes.node(CRITIC_ROLE))
    state.prompt(nodes.key("draft_view"), render_fenced(critic_round.view()))
    return _routed(
        ROUTE_REVIEW if merged.drafts else ROUTE_SETTLED, critic_round.summary()
    )


def route_review(
    valid_model: dict, ctx, keys: GraphKeys, nodes: FrameworkNodes
) -> Event:
    """Park what one critic pass's outcome carries, and take the edge it names.

    It reads one framework's drafts, marks and rulings from the session, and
    routes to ``accept`` or ``revise``. Rulings that do not reconcile raise
    nothing here: the ``revise`` edge of the second look ends at
    :func:`fail_review`, which raises.

    The check runs here rather than in :func:`assemble_report` because
    re-asking a malformed critic means deciding *before* assembly whether it is
    malformed. The whole judgement is the
    :class:`~katra.critic_round.CriticRound`'s: it returns an
    :class:`~katra.critic_round.Accepted`, a
    :class:`~katra.critic_round.Reask` or a
    :class:`~katra.critic_round.Failed`, and this function parks
    what the value carries and routes on which one it got. Clean output routes
    to ``accept``, and so does a ruling code drops without a re-ask
    (:func:`~katra.critic.settle_in_code`). A critic that dropped a ruling,
    ruled one ID two different ways, or hung a ``needs-info`` verdict on an
    element the model does not contain, routes to ``revise``, with the failing
    rulings and the problem list parked where the re-ask prompt reads them.

    Both of a framework's review nodes run this same function. What differs
    is where their ``revise`` edge points (``recritic`` for the first look,
    ``critic_failed`` for the second), exactly as the two validate nodes share
    one function. The second look is told apart by the ``first_review`` key
    the first look parked: the round merges the re-ask onto it, ``reviewed``
    is rewritten so ``assemble`` reads the merged set and never the re-ask's
    own, and what the re-ask changed beyond its brief is recorded on the
    marks beside the first pass's problems.

    **Both of this framework's keys are read from state rather than bound as
    parameters**, and that is what makes N critics expressible at all: ADK binds
    a FunctionNode's parameters by name, and a name derived per framework cannot
    be spelled in a signature. Reading them keeps the absence handling
    honest. An absent ``reviewed`` key reads as no rulings. A batch call that
    returns no text leaves its batch with no rulings
    (:func:`~katra.batch_calls.batch_answers`). Output with no ruling is
    output that dropped every draft, so it takes the ``revise`` edge the graph
    already has: one bounded re-ask, then ``critic_failed`` raises the
    ``CriticOutputError`` that names what did not reconcile.

    An absent *drafts* key is the narrower case: a graph entered past this
    framework's own ``merge`` has none, and an empty draft set with an empty
    ruling set reconciles, which is the honest reading of a framework that
    drafted nothing.

    An absent *reviewed* key with no drafts beside it is the ``settled`` route
    out of ``merge``: the lanes drafted nothing, the critic was never called,
    and an empty ruling set against an empty draft set reconciles, so the same
    check takes ``accept``. A draft its own grounds make conditional does not
    reach here that way. It is shown to the critic like any other, and a
    ruling missing for it is a dropped draft the re-ask is asked to supply.
    """
    state = keys.state(ctx)
    critic_round = _parked_round(
        state, typed_graph(state, SystemModel.model_validate(valid_model)), nodes
    )
    emitted = claims_of(nodes.parked(PARKED_REVIEWED).of(state))
    recorded = list(critic_round.marks.unreconciled_rulings)
    first = nodes.parked(PARKED_FIRST_REVIEW).of(state)
    if first is None:
        outcome: Accepted | Reask | Failed = critic_round.first(emitted)
    else:
        merged, drift = critic_round.merge(
            FirstPass(first, nodes.parked(PARKED_REPAIRABLE).of(state) or []), emitted
        )
        state.put(nodes.parked(PARKED_REVIEWED), {"claims": merged})
        recorded += drift
        outcome = critic_round.outcome(merged)
    if isinstance(outcome, Reask):
        # ``first_review`` is the first pass in the spelling the second look
        # merges onto.
        for artifact, text in outcome.rendered_artifacts.items():
            state.prompt(nodes.key(artifact), text)
        state.put(nodes.parked(PARKED_FIRST_REVIEW), outcome.first.rulings)
        state.put(nodes.parked(PARKED_REPAIRABLE), outcome.first.repairable)
    # What code dropped without a re-ask is recorded on every route, so the
    # report says the critic returned it even when nothing else went wrong.
    recorded += outcome.settled
    if isinstance(outcome, Accepted):
        # The marker ``assemble`` reads a framework as finished by. ``reviewed``
        # alone cannot say so: it holds the first critic's malformed rulings for
        # as long as the re-ask runs.
        state.put(nodes.parked(PARKED_ACCEPTED), True)
    else:
        # Recorded onto this framework's marks before the re-ask runs, so the
        # report says how the first pass failed even when the re-ask repairs it
        # completely.
        recorded += outcome.problems
    if recorded != critic_round.marks.unreconciled_rulings:
        # Merged rather than assigned: ``marks`` already holds what fan-in
        # produced, and a second look must not drop it.
        _put_unreconciled(state, nodes, critic_round.marks, recorded)
    if isinstance(outcome, Accepted):
        return _routed(ROUTE_ACCEPT, {"reviewed_count": outcome.count})
    return _routed(ROUTE_REVISE, outcome.revise_output)


def _parked_round(
    state: SessionState,
    graph: SystemGraph,
    nodes: FrameworkNodes,
    *,
    accepted: bool = True,
) -> CriticRound:
    """One framework's round over the artifacts its ``merge`` node parked.

    ``accepted`` false reads the drafts as absent, for a framework whose
    router has not accepted yet (see :func:`_framework_block`).
    """
    return CriticRound.of(
        nodes.name,
        graph,
        _drafts_of(
            nodes.parked(PARKED_DRAFTS).of(state) if accepted else None, nodes.package
        ),
        AnalysisMarks.model_validate(nodes.parked(PARKED_MARKS).of(state) or {}),
        quotes_checked=parked_quotes_checked(state, nodes),
        ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
    )


def _drafts_of(drafts: list | None, package: FrameworkPackage) -> list[Claim]:
    """One framework's parked drafts, revalidated as its own record type."""
    return [package.record.model_validate(draft) for draft in drafts or []]


def fail_review(valid_model: dict, ctx, keys: GraphKeys, nodes: FrameworkNodes) -> dict:
    """Terminal node: this framework's critic re-ask still did not reconcile.

    Reached only on the ``revise`` edge out of ``rereview``, which means the
    check found problems on the second look. Raising propagates out of the
    runner as a failed job — not a *rejected* one: rejection means the input
    failed the validity gate and carries ``ValidationIssue``s, whereas a critic
    that will not return its own drafts whole is our defect and has none. The
    error is :class:`~katra.critic.CriticNotReconciled`, which names the
    framework and the re-ask node, so the job stores a typed failure.

    The two keys are read from state for the reason :func:`route_review` gives,
    and it matters most of all here: this is the node a silent critic *reaches*,
    so a binding failure would kill the run at the node whose job is to report
    why it died.
    """
    state = keys.state(ctx)
    # The second look parked the merged set on ``reviewed`` and routed here, so
    # the round's outcome over it is the Failed that names what still does not
    # reconcile.
    outcome = _parked_round(
        state, typed_graph(state, SystemModel.model_validate(valid_model)), nodes
    ).outcome(claims_of(nodes.parked(PARKED_REVIEWED).of(state)))
    if isinstance(outcome, Failed):
        raise CriticNotReconciled(
            str(outcome.error), nodes.name, nodes.node(RECRITIC_ROLE)
        ) from outcome.error
    raise AssertionError("fail_review reached on reconciled critic output")


def assemble_report(
    valid_model: dict,
    ctx,
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    disclaimers: Mapping[FrameworkName, str],
    domain_packs: list | None,
) -> dict[str, Any]:
    """Build the report body deterministically from every critic's rulings.

    It writes one :class:`Analysis` to the session, and returns its counts. A
    trigger that finds a framework still running, or the report already
    written, writes nothing and says so in its output. It raises
    :class:`MissingFrameworkOptions` where the driver seeded no options for a
    framework that needs them, and the critic's error where the rulings do not
    reconcile with the drafts.

    **The one node that sees more than one framework.** Every framework's
    subgraph fans back in here, and this is where N blocks become one
    :class:`Analysis` over the one shared model. It reads each framework's four
    parked artifacts off its own keys rather than through ADK parameter binding,
    because the keys are derived per framework and a function signature cannot
    be written per selection.

    Reached only on the ``accept`` edge of every framework's router, so each
    mechanical check has already passed in :func:`route_review`. The
    :class:`~katra.critic_round.CriticRound` re-runs it and fails
    closed regardless — nothing reaches the report on output that did not
    survive the gate — then splits each framework's ruled claims into the
    actionable and rejected arrays by verdict rather than any model's say-so.

    **Absent keys are read as absent rather than as zero.** A graph driven from a
    seeded state that never ran a framework's ``merge`` has no drafts, no marks
    and no coverage for it, and each records that way: an empty block whose
    coverage list is empty says "no account" where a fabricated row of zeros
    would say "looked and found nothing". ``domain_packs`` is the same case one
    node earlier — a graph entered past ``prepare`` was given no packs, and an
    empty list says so.

    The one mark this node adds is :func:`_model_marks`, which is about the
    shared System Model rather than about any framework's claim. It is derived
    here because one model serves N blocks: deriving it per framework would put
    the same finding in the report N times.

    **This node is triggered once per framework, and it assembles on the last
    of those triggers only.** ADK schedules a ``FunctionNode`` on each incoming
    trigger rather than on all of its predecessors, so a two-framework job
    reaches here twice. :func:`_framework_finished` is the gate: a trigger that
    finds any selected framework still running returns without building
    anything, and the trigger that finds them all finished builds the one
    report. A two-framework job therefore builds one report rather than an
    incomplete one it then overwrites.

    Refusing the later triggers as well as the earlier ones is what makes it
    exactly one. Once every framework is finished, every remaining trigger would
    compose the same blocks from the same parked artifacts, so a second pass
    can only use the time again — and :data:`~katra.graph_state.STATE_ANALYSIS`, already
    written, is what says the pass happened.

    **Two triggers that run at once are not serialized, and need not be.** Node
    bodies run on the worker pool, and the gate is a read of the session state
    followed by a write, so two triggers that both find every framework
    finished before either writes both assemble. What keeps that safe is the
    assembly, not the gate: it is a pure function of the parked artifacts, so
    both passes write the same value and the second uses time and does no other
    harm. A lock here would give one assembly instead of two identical ones,
    but it would put a lock on the one node every framework's route ends at.

    **A join node is the wrong fix here**, and the run-time gate is why. ADK's
    ``JoinNode`` waits for *all* predecessors to complete, and a refused
    framework's subgraph never runs, so its terminal node never completes and the
    join would never fire. This gate reads each framework's own finished state
    instead, where a refusal is one of the two ways to be finished.
    """
    model = SystemModel.model_validate(valid_model)
    state = keys.state(ctx)
    options = STATE_FRAMEWORK_OPTIONS.of(state) or {}
    # Checked on every trigger, before the gate, because it is a driver contract
    # rather than assembly work: a job whose options are missing says so on the
    # first framework to finish rather than on the last.
    _check_options(frameworks, options)
    pending = [
        name
        for name in frameworks
        if not _framework_finished(state, FrameworkNodes(name))
    ]
    if pending or STATE_ANALYSIS.of(state) is not None:
        return {"assembled": False, "pending_frameworks": pending}
    record = STATE_ASSERTION_CATALOG.of(state)
    assertions = None if record is None else AssertionRecord.model_validate(record)
    catalog = catalog_of(assertions)
    graph = RecordGraph.of_projected(model, catalog)
    blocks = []
    for name in frameworks:
        block = _framework_block(
            FrameworkNodes(name),
            state,
            graph,
            disclaimers[name],
            options.get(name) or {},
        )
        sources = claim_sources(block.all_claims(), graph)
        blocks.append(block.model_copy(update={"claim_sources": sources}))
    repair = STATE_MODEL_REPAIR.of(state)
    analysis = Analysis(
        system_model=model,
        boundary_crossings=model.boundary_crossings(),
        analyses=blocks,
        marks=_model_marks(
            model, graph, diagram_readings(STATE_DIAGRAM_READINGS.of(state))
        ),
        domain_packs=list(domain_packs or []),
        model_repair=None if repair is None else ModelRepair.model_validate(repair),
        assertions=assertions,
        unbased_controls=_flags_of(
            UnbasedControl,
            STATE_UNBASED_CONTROLS.of(state),
            model,
            control_flag_stated,
        ),
        unbased_attributes=_flags_of(
            UnbasedAttribute,
            STATE_UNBASED_ATTRIBUTES.of(state),
            model,
            attribute_flag_stated,
        ),
    )
    state.put(STATE_ANALYSIS, analysis.to_state())
    return {
        "claim_count": sum(len(block.claims) for block in blocks),
        "rejected_count": sum(len(block.rejected_claims) for block in blocks),
        "framework_count": len(blocks),
    }


def _framework_finished(state: SessionState, nodes: FrameworkNodes) -> bool:
    """Has this framework reached a state its block can be built from?

    Two ways, and a framework takes exactly one of them. Its own router wrote
    the ``accepted`` marker, which is what says its critic reconciled; or its
    precondition refused it at ``prepare``, which is what sent it down the
    ``skip`` route with no subgraph to run at all. A framework part-way through
    its lanes, or one whose critic is in the bounded re-ask, has taken neither.

    The refusal half reads :data:`_REFUSALS`, the same table that says *why*
    a refused framework did not run, so what counts as a refusal is written
    down once.

    A graph entered past ``prepare`` wrote no precondition key, and
    :func:`_refusal` reads that absence as ``satisfied``. This reads it
    the same way: such a framework is finished once it is accepted, and never
    by refusal.
    """
    if nodes.parked(PARKED_ACCEPTED).of(state):
        return True
    return str(nodes.parked(PARKED_PRECONDITION).of(state)) in _REFUSALS


class MissingFrameworkOptions(ValueError):
    """A driver ran a framework without seeding the options that framework needs.

    **A driver contract, checked where it is first readable.** Options are job
    data rather than graph shape, so the driver seeds them per run
    (:data:`~katra.graph_state.STATE_FRAMEWORK_OPTIONS`); a package that declares a
    required option cannot have its block built without one, because no package field
    carries a default and inventing one is the thing this whole path refuses to do.

    Named and raised early rather than left to fail inside a block's own
    construction. Without this, a driver that forgot the key got a raw Pydantic
    error out of a scope helper, naming a model rather than the framework, the
    option or the key to seed — and it arrived after the provider billed every
    node either way.
    """


def _check_options(
    frameworks: Sequence[FrameworkName], options: Mapping[str, Any]
) -> None:
    """Every selected framework's options are present and well-formed, or raise.

    Checked over the whole selection at once so a driver missing two is told
    about two. The values themselves go through each package's own options model,
    which is the one declaration of what that framework needs.
    """
    problems = []
    for name in frameworks:
        try:
            package_for(name).options.model_validate(options.get(name) or {})
        except ValidationError as exc:
            fields = sorted({error_place(error) or "options" for error in exc.errors()})
            problems.append(f"{name}: {', '.join(fields)}")
    if problems:
        raise MissingFrameworkOptions(
            f"the job's options do not satisfy every selected framework"
            f" ({'; '.join(problems)}); a driver seeds them under"
            f" {STATE_FRAMEWORK_OPTIONS!r}, and no package field carries a default"
        )


def _framework_block(
    nodes: FrameworkNodes,
    state: SessionState,
    graph: SystemGraph,
    disclaimer: str,
    options: Mapping[str, Any],
) -> FrameworkAnalysis:
    """One framework's finished analysis block, from its own parked artifacts.

    ``graph`` is the typed graph of the model and of the catalog of the job,
    which the applicability of the package reads.

    The block type is the package's own, so a package's narrowed claim arrays and
    narrowed summary are built here rather than validated into existence
    downstream. Its summary comes from that same type
    (:meth:`~katra.claims.FrameworkAnalysis.summarize`), which is what
    keeps the count the block declares and the count its own validator recomputes
    from disagreeing.

    **A mark lands on the block that declares it.** The fan-in produces one
    :class:`~katra.claims.AnalysisMarks` carrying every mark kind; only
    the fields this block type actually declares are set from it. That is how
    STRIDE's ``missing_mitigations`` reaches a STRIDE block while a framework
    that recommends nothing carries no such field and is handed nothing —
    without either side naming the other.

    **A refused framework reaches here too**, on its ``skip`` route out of
    ``prepare`` rather than through its own critic. Every key its subgraph would
    have written is absent, so its claims, coverage and marks read as absent
    already; the one thing it adds is its block's own ``scope``, which states why
    the framework did not run. That is what keeps the envelope's own check
    answerable — the analyses must answer the job's frameworks in order, with
    none dropped — while the framework's judgement stays unspent.

    **An option a block declares as a field is stamped from the job's own
    selection.** ASVS records the level it ruled at, so a reader holding the
    block alone can tell which requirement set produced the answer. The rule is
    :func:`~katra.frameworks.option_fields`: a field named after an
    option gets that option's value. A package whose block declares no such
    field is handed nothing.
    """
    schemas = nodes.schemas
    package = nodes.package
    # An earlier trigger of ``assemble`` (see :func:`assemble_report`) can
    # arrive while this framework is still running: after ``merge`` parked its
    # drafts and before its critic ruled, or while a re-ask is replacing a
    # malformed first ruling still sitting on ``reviewed``. Either way reading
    # the drafts against those rulings would fail the whole job as a critic
    # that dropped every draft. A framework whose router did not accept
    # therefore reads as unfinished: no drafts, no rulings. A critic that never
    # reconciles is caught on its own router, which raises in ``critic_failed``.
    accepted = bool(nodes.parked(PARKED_ACCEPTED).of(state))
    critic_round = _parked_round(state, graph, nodes, accepted=accepted)
    outcome = critic_round.outcome(
        claims_of(nodes.parked(PARKED_REVIEWED).of(state) if accepted else None)
    )
    if isinstance(outcome, Failed):
        raise outcome.error
    # Code decides coverage, with no model call (ADR 0172): a finding a row
    # covers leaves ``claims`` for ``mitigated_claims``.
    split = mitigated(outcome.claims, package, held_controls(state))
    claims, returned, back = returned_to_deferred(
        split.uncovered,
        outcome.rejected,
        nodes.parked(PARKED_UNDEFERRED).of(state) or {},
        package.record,
    )
    rejected = outcome.rejected
    # A returned claim leaves the block, so each mark on it leaves too.
    marks = critic_round.marks.on_claims(
        [claim.id for claim in (*claims, *split.covered, *rejected)]
    )
    retrieved = nodes.parked(PARKED_RETRIEVED).of(state) or Retrieved(
        knowledge_docs=[], fired_rules=[], catalog_leads=None
    )
    refusal = _refusal(package, nodes.parked(PARKED_PRECONDITION).of(state))
    return schemas.block(
        framework=package.name,
        framework_version=package.version,
        disclaimer=disclaimer,
        claims=claims,
        mitigated_claims=split.covered,
        rejected_claims=rejected,
        scope=schemas.block.scope_entries(
            lanes=package.lanes,
            claims=(*claims, *split.covered, *rejected),
            options=options,
            refusal=refusal,
            deferred={**(nodes.parked(PARKED_DEFERRED).of(state) or {}), **back},
            ruled_out=nodes.parked(PARKED_RULED_OUT).of(state) or {},
            ruled_in=nodes.parked(PARKED_RULED_IN).of(state) or {},
        ),
        # A refused precondition answers for every unit in the scope already.
        applicability=(
            package.record.applicability(graph, options) if refusal is None else []
        ),
        coverage=[
            LaneCoverage.model_validate(row)
            for row in nodes.parked(PARKED_COVERAGE).of(state) or []
        ],
        returned_claims=returned,
        mitigating_rows=split.rows,
        quotes_checked=critic_round.quotes_checked,
        fired_rules=retrieved["fired_rules"],
        candidate_rules_version=package.candidate_rules_version,
        knowledge_docs=retrieved["knowledge_docs"],
        catalog_leads=retrieved["catalog_leads"],
        summary=schemas.block.summarize(claims, rejected),
        **{
            field: value
            for field, value in marks.model_dump(mode="json").items()
            if field in schemas.block.model_fields
        },
        **option_fields(schemas.block, options),
    )


# What a refused framework's block says about each lane that did not run, by
# the state its own precondition answered. **The two are never collapsed**,
# because the remedy differs: ``refuted`` says do not name this framework for
# this system, and ``undecidable`` says the input never said, which the
# submitter answers by submitting more.
# partial: the other result lets the framework run
_REFUSALS: Mapping[PreconditionResult, ScopeRefusal] = MappingProxyType(
    {
        "refuted": ScopeRefusal(
            "not-applicable",
            "the {framework} precondition refutes this system, so no {framework}"
            " lane ran; this framework does not apply to a system of this shape",
        ),
        "undecidable": ScopeRefusal(
            "undecidable",
            "the input never says whether {framework} applies to this system, so"
            " no {framework} lane ran; submitting more about the system settles it",
        ),
    }
)


def _refusal(
    package: FrameworkPackage, result: PreconditionResult | None
) -> ScopeRefusal | None:
    """Why this framework did not run, as a scope state and a reason, or ``None``.

    What the reason is *used for* is the block's own — the neutral base answers
    in lanes, and a package holding a requirement catalog answers in
    requirements. What the reason *says* is the graph's, because the gate is the
    graph's.

    ``result`` is read as ``satisfied`` when the key is absent, which is a graph
    entered past ``prepare``: the eval harness's analysis mode seeds a blessed
    model and runs no gate, and reporting a refusal there would describe one that
    never happened.
    """
    refusal = _REFUSALS.get(result or "satisfied")
    if refusal is None:
        return None
    return ScopeRefusal(
        refusal.state, refusal.reason.format(framework=package.display_name)
    )


# --- Assembly ---------------------------------------------------------------


@dataclass(frozen=True)
class Pipeline:
    """The built graph plus the static provenance every run stamps.

    ``node_models`` is the *configured* route each LLM node was bound to
    (``vertex_ai/gemini-2.5-pro``) — what the run asked for, which the report
    records as ``requested_model``. Deterministic nodes carry none.

    ``tier_sampling`` is the resolved clear block the report records once per
    binding; ``node_sampling`` is the same values keyed by graph node, so a
    fingerprint can be computed for a node without re-walking the tier config.

    There is deliberately **no** ``node_fingerprints`` here. A fingerprint's
    model half is the *served* build, which is only known once a node has
    actually run and answered, so it is computed per node *execution* in
    :mod:`katra.pipeline` rather than once at build time.

    ``instruction_sha256`` is the other half of "what produced this report", and
    the half the fingerprint cannot reach: it digests every LLM node's composed
    instruction and output schema, so a prompt, skill or schema edit moves it
    while the model and sampling stand still. See :func:`instruction_digest`.
    """

    workflow: Workflow
    node_models: dict[str, str]
    tier_sampling: dict[Binding, TierSampling]
    node_sampling: dict[str, TierSampling]
    instruction_sha256: str
    #: What each LLM node was told, per node: its size and its own digest. The
    #: hash above says that a prompt or a schema changed; this says which node's
    #: instruction moved and by how much. A schema edit moves no row here.
    node_instructions: dict[str, InstructionSize]
    #: What each LLM node is told and how much input its model reads, which
    #: the admission measures a job's rendered sources against (ADR 0156).
    prompt_bounds: PromptBounds
    #: The selection this graph was built for, in block order. A driver needs it
    #: to stamp the job's own ``frameworks`` list, and the envelope checks the two
    #: agree — so it rides with the built graph rather than being passed beside it.
    frameworks: tuple[FrameworkName, ...]
    #: This graph's node names against the tier keys they resolve on. Built per
    #: selection (:func:`tier_node_by_graph_node`), so a caller computing a
    #: fingerprint reads it from here rather than rebuilding it.
    tier_nodes: dict[str, str]
    #: Each LLM graph node against the binding it runs on: the key of the model
    #: setting it took. The report row of each node records it.
    node_bindings: dict[str, Binding]
    #: Whether this graph holds an ``extract`` node. The entries that are
    #: seeded a model hold none (:data:`EXTRACTING_ENTRIES`), and the report of
    #: such a run names no extraction format and no extraction strategy.
    extracts: bool
    #: How far this deployment required criticism to sit from the analysis it
    #: checks. Carried on the built graph rather than looked up where the report
    #: is stamped, because the tier config is what enforced it and the driver
    #: holds no config — the same reason ``instruction_sha256`` rides here.
    review_independence: ReviewIndependence = "shared"

    def model_agents(self) -> dict[str, LlmAgent]:
        """Each node of the built graph that calls a model, by its name."""
        graph = self.workflow.graph
        return {
            node.name: node
            for node in (graph.nodes if graph else ())
            if isinstance(node, LlmAgent)
        }


def _generate_content_config(sampling: TierSampling) -> types.GenerateContentConfig:
    """One node's own tier's decoding params, and nothing else.

    ``resolve_sampling`` hands each node its :class:`TierSampling`, so nodes on
    different tiers never share one graph-wide constant.

    **The per-request timeout is not here, and no ``http_options`` is set.**
    ADK hands ``types.HttpOptions.timeout`` to LiteLLM unchanged, the field is
    documented in milliseconds, and LiteLLM reads seconds. So the timeout is a
    LiteLLM kwarg on the adapter, where the unit is LiteLLM's own — see
    :func:`~katra.binding.build_tier_adapters`. Nothing in this file
    reads ``config/resilience.toml``, which is why no builder below
    carries it.
    """
    return sampling.to_generate_content_config()


def _llm_node(
    *,
    name: str,
    tier_node: str,
    instruction: str,
    output_schema: Any,
    output_key: str,
    resolve_model: ModelResolver,
    resolve_sampling: SamplingResolver,
    closing: str | None = None,
    idle: tuple[GraphKeys, StateKey[list[str]], str] | None = None,
    answer: Callable[..., Any] | None = None,
) -> LlmAgent:
    """One LLM node: its model, its full instruction, its emitted schema.

    ``include_contents='none'`` is set explicitly: a node sees its instruction
    and the state templated into it, never the transcript of the nodes before
    it. Model *and* sampling are resolved off the one canonical node name
    (:func:`tier_node_by_graph_node`), so each node runs on its own tier's
    decoding params from the config shared with the eval suite — no node on
    library defaults, none on another tier's sampling. The tier key is passed in
    rather than looked up, because the map is built per selection and the
    caller already holds it. The per-request timeout is not here: it rides the
    adapter ``resolve_model`` returns.

    ``closing`` is text the node reads last, as one more part of its user turn
    (:func:`append_to_user_turn`).

    ``idle`` is a lane agent's graph keys, state key and lane name for
    :func:`answer_when_idle`, which runs first so an idle lane sends nothing.

    ``answer`` is a callback that makes the node's calls itself and answers
    for them, as the critic nodes do for their batches
    (:func:`critic_callback`). It runs last, so the prefix is recorded first.

    Every node records its instruction's stable prefix for the call that
    follows, so a tier whose model caches a prefix can mark where it ends
    (:mod:`katra.prompt_cache`).
    """
    callbacks: list[Callable[..., Any]] = [
        remember_stable_prefix(stable_prefix(instruction)),
        *([answer_when_idle(*idle, output_schema)] if idle else []),
        *([append_to_user_turn(closing)] if closing else []),
        *([answer] if answer else []),
    ]
    return LlmAgent(
        name=name,
        model=resolve_model(tier_node),
        instruction=instruction,
        output_schema=output_schema,
        output_key=output_key,
        include_contents="none",
        generate_content_config=_generate_content_config(resolve_sampling(tier_node)),
        before_model_callback=callbacks or None,
    )


def answer_when_idle(
    keys: GraphKeys,
    key: StateKey[list[str]],
    lane: str,
    output_schema: type[ProposalBatch],
) -> Callable[..., LlmResponse | None]:
    """A callback that answers an empty batch for a lane ``prepare`` marked idle.

    The lane's closed unit set has nothing left in it, so a model call could
    only file a claim on a unit the job did not ask for. The lane still finishes
    with an emission, which the join waits for and the fan-in reads.
    """
    empty = output_schema(claims=[]).model_dump_json(include={"claims"})

    def callback(callback_context: Any, llm_request: Any) -> LlmResponse | None:
        if lane not in (key.of(keys.state(callback_context)) or ()):
            return None
        return LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=empty)])
        )

    return callback


def append_to_user_turn(text: str) -> Callable[..., None]:
    """A callback that adds ``text`` as the last part of the request's user turn.

    The position is the point: QA-2026-09-26-01-E2 measured a lane instruction
    here and E4 measured the same words inside the instruction, where they lost
    most of their effect. The eval harness's lane replay appends the same part,
    so a replayed request is still the one the lane sent.
    """

    def callback(callback_context: Any, llm_request: Any) -> None:
        turn = llm_request.contents[-1] if llm_request.contents else None
        if turn is None or turn.role != "user":
            llm_request.contents.append(types.Content(role="user", parts=[]))
            turn = llm_request.contents[-1]
        turn.parts = [*(turn.parts or []), types.Part(text=text)]

    return callback


def _extract_node(
    keys: GraphKeys,
    prompt_loader: MarkdownLoader,
    resolve_model: ModelResolver,
    resolve_sampling: SamplingResolver,
    join_limit: int | None,
) -> LlmAgent:
    """The extraction node, shared by the production graph and eval mode 1.

    ``join_limit`` is the input tokens that the model of ``extract`` reads
    beside its output, which the join input must fit, or ``None`` where
    litellm's table does not hold the model.

    The node also answers, in several calls, a job whose sources are diagrams
    (ADR 0173) and a job whose text does not fit one call (ADR 0174):
    :func:`extract_callback`.
    """
    return _llm_node(
        name=EXTRACT_NODE,
        tier_node=_SHARED_TIER_NODES[EXTRACT_NODE],
        instruction=compose_extract_prompt(prompt_loader),
        output_schema=EmittedSystemModel,
        output_key=STATE_EXTRACTED_MODEL,
        resolve_model=resolve_model,
        resolve_sampling=resolve_sampling,
        answer=extract_callback(
            keys,
            compose_extract_diagram_prompt(prompt_loader),
            compose_extract_section_prompt(prompt_loader),
            compose_extract_join_prompt(prompt_loader),
            join_limit,
        ),
    )


#: The placeholder of ``prompts/extract-join.md`` that holds the roster, the
#: stubs and the conflicts of the join call. The call renders its own.
JOIN_KEY = "join_input"


def extract_callback(
    keys: GraphKeys,
    diagram_template: str,
    section_template: str,
    join_template: str,
    join_limit: int | None,
) -> Callable[..., Any]:
    """The model callback of ``extract``.

    A job of one call (:func:`~katra.sections.extract_plan` gives ``None``)
    gets no answer here, and ADK sends its one call. Each other job takes
    the calls of its plan, each in a place of its job
    (:func:`~katra.batch_calls.job_places`):

    * one call for each batch of the parts of the diagrams that code models
      (ADR 0173), which build their model
      (:func:`~katra.diagram_model.build_model`);
    * one call for each section of the text (ADR 0174), and one re-ask of a
      section call whose answer gives no model, with the fault named;
    * one join call, where the merge has a decision to make
      (:mod:`katra.merge`). Its input must fit ``join_limit``, the input
      tokens of the model of ``extract``, or ``None`` where that is not
      known.

    The node answers one emission, metered as every call. A job of diagrams
    alone answers the model that code built. Each other job writes the merged
    model to :data:`~katra.graph_state.STATE_MERGED_MODEL`, and answers its elements
    with their first citations. A call whose answer holds no text makes the node answer
    with no text (:func:`~katra.batch_calls.silent_answer`), as the job whose
    one call wrote nothing. A section answer that fails twice, and a join
    answer that gives no model, fail the job with a typed failure
    (:class:`~katra.merge.MergeAnswerFailed`).
    """
    remember_diagram = remember_stable_prefix(stable_prefix(diagram_template))
    remember_section = remember_stable_prefix(stable_prefix(section_template))
    remember_join = remember_stable_prefix(stable_prefix(join_template))

    async def callback(callback_context: Any, llm_request: Any) -> LlmResponse | None:
        state = keys.state(callback_context)
        plan = STATE_EXTRACT_PLAN.of(state)
        if plan is None:
            return None
        texts = seeded_source_texts(STATE_SOURCE_TEXTS.of(state))
        readings = diagram_readings(STATE_DIAGRAM_READINGS.of(state))
        structures = {
            label: reading
            for label in plan["drawn"]
            if isinstance(reading := readings.get(label), DiagramStructure)
        }

        async def diagrams() -> tuple[dict[str, Any], list[LlmResponse]]:
            remember_diagram(callback_context, llm_request)
            return await _diagram_answers(
                callback_context,
                llm_request,
                diagram_template,
                structures,
                plan["drawn_input"],
            )

        async def sections() -> tuple[list[SystemModel | None], list[LlmResponse]]:
            remember_section(callback_context, llm_request)
            return await _section_models(
                callback_context,
                llm_request,
                section_template,
                plan["texts"],
                texts,
            )

        drawn, answered = await asyncio.gather(diagrams(), sections())
        responses = [*drawn[1], *answered[1]]
        if (silent := silent_answer(responses)) is not None:
            return silent
        units = []
        if structures:
            try:
                model = diagram_model.build_model(structures, texts, drawn[0])
            except diagram_model.DiagramAnswerError as exc:
                raise RowsAnswerError(exc) from exc
            units.append(merge.MergeInput(model))
        if not plan["texts"]:
            (only,) = units
            emitted = json.dumps(emitted_model(only.model.model_dump(mode="json")))
            return answer_of(emitted, responses)
        voices = section_voices(plan_sections(plan["texts"]), texts)
        units += [
            merge.MergeInput(model, unit["label"], voice)
            for unit, model, voice in zip(
                plan["texts"], answered[0], voices, strict=True
            )
            if model is not None
        ]
        try:
            assembly = merge.assemble(units, readings)
        except ValidationError as exc:
            raise merge.MergeAnswerFailed(
                f"the section answers give no model: {exc.error_count()} faults",
                "section_answers_invalid",
            ) from exc
        answer = None
        if assembly.needs_join():
            remember_join(callback_context, llm_request)
            answer, joined = await _join_answer(
                callback_context,
                llm_request,
                join_template,
                assembly,
                join_limit,
            )
            responses.append(joined)
            if (silent := silent_answer(responses)) is not None:
                return silent
        try:
            merged = assembly.model(answer)
        except (merge.JoinAnswerError, ValidationError) as exc:
            raise merge.MergeAnswerFailed(
                f"the merge gives no model: {type(exc).__name__}",
                "section_answers_invalid" if answer is None else "join_answer_invalid",
            ) from exc
        dumped = merged.model_dump(mode="json")
        state.put(STATE_MERGED_MODEL, dumped)
        by_unit = assembly.elements_by_unit(merged)
        # In the order of the calls of ``assert``: the diagrams first.
        state.put(
            STATE_SECTION_ELEMENTS,
            [[], *by_unit] if plan["drawn"] and not structures else by_unit,
        )
        return answer_of(json.dumps(emitted_model(dumped)), responses)

    return callback


async def _diagram_answers(
    context: Any,
    llm_request: Any,
    template: str,
    structures: Mapping[str, DiagramStructure],
    drawn_input: str | None,
) -> tuple[dict[str, Any], list[LlmResponse]]:
    """The checked rows of each part of ``structures``, and each response:
    one call for each batch of parts. ``drawn_input`` is the diagrams as each
    call reads them in place of the job's sources, or ``None`` where the
    job's sources are the diagrams alone."""
    if not structures:
        return {}, []
    parts = diagram_model.drawn_parts(structures)
    cut = diagram_model.batches(parts)
    if len(cut) > diagram_model.MAX_DIAGRAM_BATCHES:
        raise ValueError(
            f"the diagrams of the job give {len(parts)} parts, which need"
            f" {len(cut)} calls; the admission allows at most"
            f" {diagram_model.MAX_DIAGRAM_BATCHES}"
        )
    shared = {} if drawn_input is None else {STATE_INPUT_TEXT: drawn_input}
    requests = [
        BatchRequest(
            {**shared, diagram_model.ROWS_KEY: rows}, {"batch": number, "of": len(cut)}
        )
        for number, rows in enumerate(diagram_model.batch_rows(parts), start=1)
    ]
    answers, responses = await batch_answers(
        context,
        llm_request,
        template,
        requests,
        answer_reader(diagram_model.DiagramRows),
        schema=diagram_model.DiagramRows,
    )
    if silent_answer(responses) is not None:
        return {}, responses
    rows: dict[str, Any] = {}
    try:
        for batch, (answer,) in zip(cut, answers, strict=True):
            read = diagram_model.DiagramRows.model_validate(answer)
            rows |= diagram_model.checked_rows(batch, read)
    except diagram_model.DiagramAnswerError as exc:
        raise RowsAnswerError(exc) from exc
    return rows, responses


async def _section_models(
    context: Any,
    llm_request: Any,
    template: str,
    units: Sequence[TextCall],
    texts: Mapping[str, str],
) -> tuple[list[SystemModel | None], list[LlmResponse]]:
    """The model of each text call of the plan, and each response.

    A section answer whose model does not validate gets one re-ask of that
    same call, with the place and the message of each fault in its turn, as
    data and with no value of the answer. A job gets at most
    :data:`~katra.sections.MAX_SECTION_REASKS` re-asks, so more faults, and a
    second fault of one section, raise :class:`~katra.merge.MergeAnswerFailed`.
    A call whose answer holds no text gives ``None``, and the node answers
    with no text.
    """
    if not units:
        return [], []
    requests = [
        BatchRequest(
            {STATE_INPUT_TEXT: unit["input"]}, {"section": n, "of": len(units)}
        )
        for n, unit in enumerate(units, start=1)
    ]
    answers, responses = await batch_answers(
        context,
        llm_request,
        template,
        requests,
        answer_reader(EmittedSystemModel),
    )
    if silent_answer(responses) is not None:
        return [None] * len(units), responses
    models: list[SystemModel | None] = []
    faults: dict[int, str] = {}
    for index, (unit, (answer,)) in enumerate(zip(units, answers, strict=True)):
        try:
            models.append(_section_model(answer, unit["label"], texts))
        except ValidationError as exc:
            models.append(None)
            faults[index] = render_fenced(
                [
                    {
                        "place": error_place(error),
                        "fault": error["msg"],
                    }
                    for error in exc.errors(include_url=False, include_input=False)
                ]
            )
    if not faults:
        return models, responses
    if len(faults) > MAX_SECTION_REASKS:
        raise merge.MergeAnswerFailed(
            f"{len(faults)} section answers give no model, and a job gets at most"
            f" {MAX_SECTION_REASKS} re-asks",
            "section_answers_invalid",
        )
    reasks = [
        BatchRequest(
            requests[index].rendered,
            {
                "section": index + 1,
                "of": len(units),
                "fault": "Your answer gave no System Model. The faults follow, as"
                f" data:\n\n{fault}\n\nAnswer again.",
            },
        )
        for index, fault in faults.items()
    ]
    again, more = await batch_answers(
        context,
        llm_request,
        template,
        reasks,
        answer_reader(EmittedSystemModel),
    )
    responses = [*responses, *more]
    if silent_answer(more) is not None:
        return [None] * len(units), responses
    for index, (answer,) in zip(faults, again, strict=True):
        try:
            models[index] = _section_model(answer, units[index]["label"], texts)
        except ValidationError as exc:
            raise merge.MergeAnswerFailed(
                f"the answer of section {index + 1} gives no model, also after its"
                f" re-ask: {exc.error_count()} faults",
                "section_answer_invalid",
            ) from exc
    return models, responses


def _section_model(
    answer: Mapping[str, Any], label: str, texts: Mapping[str, str]
) -> SystemModel:
    """The model of one section call's ``answer``, with its IDs derived.

    Code writes ``label``, the label of the section's Source, on each quote.
    The answer fills the schema of a model's answer, so it reads through
    :func:`~katra.system_model.cited_model` as one.
    """
    model = SystemModel.model_validate(
        cited_model(answer, answer=True, label=label), context=LIVE_CONTEXT
    )
    return normalize_element_ids(model, texts)


async def _join_answer(
    context: Any,
    llm_request: Any,
    template: str,
    assembly: merge.Assembly,
    limit: int | None,
) -> tuple[dict[str, Any] | None, LlmResponse]:
    """The join's answer, and its response: one call. Raises
    :class:`~katra.merge.JoinInputLimit` before the call where its
    instruction and its input are above ``limit``, also with the descriptions
    cut short (:meth:`~katra.merge.Assembly.join_input`)."""

    def held(joined: str) -> int:
        return tokens_of(len(template.encode()) + len(joined.encode()))

    schema = assembly.join_schema()
    joined = assembly.join_input(lambda text: limit is None or held(text) <= limit)
    if limit is not None and held(joined) > limit:
        raise merge.JoinInputLimit(
            f"the join input counts as {held(joined):,} tokens, and the model of"
            f" extract reads at most {limit:,}"
        )
    answers, (response,) = await batch_answers(
        context,
        llm_request,
        template,
        [BatchRequest({JOIN_KEY: joined}, {"join": 1})],
        answer_reader(schema),
        schema=schema,
    )
    return (answers[0][0] if answers[0] else None), response


def park_catalog(
    ctx, keys: GraphKeys, valid_model: dict, frameworks: Sequence[FrameworkName]
) -> dict[str, Any]:
    """Resolve the catalog this head produced, park it, and stop.

    The head-only entry's terminal node, and it decides nothing of its own:
    :func:`_resolve_assertions` is the seam every catalog reaches a reader
    through, so a head scored here answered the rules a job that ran the lanes
    would have answered.
    """
    model = SystemModel.model_validate(valid_model)
    state = keys.state(ctx)
    record = _resolve_assertions(state, model, frameworks)
    state.put(STATE_ASSERTION_CATALOG, record.model_dump(mode="json"))
    # The two counts read the catalog only, so the model needs no projection.
    graph = RecordGraph.of_projected(model, record.catalog)
    return {
        "rows": len(graph.observations()),
        "subjects": len(graph.subject_nodes()),
        "issues": len(record.issues),
    }


def _pause(valid_model: dict) -> dict[str, Any]:
    """Stop a head that built no catalog. The gate has parked the model already."""
    graph = RecordGraph.of_projected(SystemModel.model_validate(valid_model), None)
    return {"elements": len(graph_elements(graph))}


def _catalog_node_func(
    keys: GraphKeys, frameworks: Sequence[FrameworkName]
) -> Callable[..., Any]:
    """The terminal catalog node, with this graph's key families and its
    selection bound to it."""

    def catalog(valid_model: dict, ctx) -> dict[str, Any]:
        return park_catalog(ctx, keys, valid_model, frameworks)

    return catalog


def _assert_node(
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    prompt_loader: MarkdownLoader,
    resolve_model: ModelResolver,
    resolve_sampling: SamplingResolver,
) -> LlmAgent:
    """The assertion node: the sources and the model in, one flat list out.

    The node also answers a job in sections in one section call for each
    section (:func:`assert_callback`, ADR 0174). Its table and its schema hold
    what ``frameworks``, the selection of the graph, reads (ADR 0182, rule 4).
    """
    predicates = vocabulary(frameworks).predicates
    return _llm_node(
        name=ASSERT_NODE,
        tier_node=_SHARED_TIER_NODES[ASSERT_NODE],
        instruction=compose_assert_prompt(prompt_loader, predicates),
        output_schema=proposal_schema(predicates),
        output_key=STATE_ASSERTION_PROPOSAL,
        resolve_model=resolve_model,
        resolve_sampling=resolve_sampling,
        answer=assert_callback(
            keys, compose_assert_section_prompt(prompt_loader, predicates)
        ),
    )


def assert_callback(keys: GraphKeys, template: str) -> Callable[..., Any]:
    """The model callback of ``assert``.

    A job that the merge of ``extract`` did not build
    (:data:`~katra.graph_state.STATE_SECTION_ELEMENTS` is absent), and a job of diagrams
    alone, get no answer here, and ADK sends their one call. Each other job makes
    one section call for each call of
    :func:`~katra.sections.assert_section_calls`, each in a place of its job.
    Each call reads its own section, or the diagrams, and the elements that
    its unit of the merge names, all zones and the flows between those
    elements (:func:`section_views`).

    The node answers the rows of every call, in order, as one proposal,
    metered as every call, and writes each call to
    :data:`~katra.graph_state.STATE_ASSERT_SECTIONS`. The resolver in ``prepare``
    applies the cap of each call, the correction of one speaker and the cap of the job
    (ADR 0174). A call whose answer holds no text makes the node answer with
    no text.
    """
    remember = remember_stable_prefix(stable_prefix(template))

    async def callback(callback_context: Any, llm_request: Any) -> LlmResponse | None:
        state = keys.state(callback_context)
        plan = STATE_EXTRACT_PLAN.of(state)
        named = STATE_SECTION_ELEMENTS.of(state)
        calls = sections.assert_section_calls(plan)
        if named is None or not calls:
            return None
        if len(named) != len(calls):
            raise merge.MergeAnswerFailed(
                f"the merge names the elements of {len(named)} units for"
                f" {len(calls)} section calls of assert",
                "section_answers_invalid",
            )
        valid, merged = STATE_VALID_MODEL.of(state), STATE_MERGED_MODEL.of(state)
        assert valid is not None, "assert runs behind the validity gate"
        assert merged is not None, "extract parks it beside the section elements"
        views = section_views(valid, merged, named)
        remember(callback_context, llm_request)
        requests = [
            BatchRequest(
                {
                    STATE_INPUT_TEXT: call["input"],
                    STATE_SYSTEM_MODEL: render_model(view),
                },
                {"section call": n, "of": len(calls)},
            )
            for n, (call, view) in enumerate(zip(calls, views, strict=True), start=1)
        ]
        answers, responses = await batch_answers(
            callback_context,
            llm_request,
            template,
            requests,
            answer_reader(CatalogProposal),
        )
        if (silent := silent_answer(responses)) is not None:
            return silent
        proposals = [CatalogProposal.model_validate(answer) for (answer,) in answers]
        state.put(
            STATE_ASSERT_SECTIONS,
            [
                AssertCall(
                    rows=len(proposal.assertions),
                    label=call["label"],
                    kind=call["kind"],
                    start=call["start"],
                    end=call["end"],
                ).model_dump(mode="json")
                for call, proposal in zip(calls, proposals, strict=True)
            ],
        )
        joined = CatalogProposal(
            assertions=[row for proposal in proposals for row in proposal.assertions]
        )
        return answer_of(joined.model_dump_json(), responses)

    return callback


def section_views(
    valid_model: Mapping[str, Any],
    merged_model: Mapping[str, Any],
    named: Sequence[Sequence[str]],
) -> list[dict[str, Any]]:
    """The System Model that each section call of ``assert`` reads, from the
    model after the repair (ruling 1 of step c of #2804).

    ``named`` gives the IDs of the merged model that each unit names. An ID
    that the repair renamed maps to the element of the same type and name
    (:func:`repair_renames`), and an element that the repair added goes into
    every view. A call does not see an element that only another section
    names.
    """
    renames = repair_renames(merged_model, valid_model)
    added = dumped_ids(valid_model) - dumped_ids(merged_model) - set(renames.values())
    return [
        section_model(valid_model, [*(renames.get(i, i) for i in ids), *added])
        for ids in named
    ]


def repair_renames(
    merged_model: Mapping[str, Any], valid_model: Mapping[str, Any]
) -> dict[str, str]:
    """Each ID of ``merged_model`` that ``valid_model`` does not hold, to the
    one element of ``valid_model`` of the same type and name that the merged
    model does not hold: the renames of the repair."""
    held = dumped_ids(valid_model)
    gone = dumped_ids(merged_model)
    by_name: dict[tuple[str, str], list[str]] = {}
    for group in ELEMENT_GROUPS:
        for element in valid_model.get(group, []):
            if element["id"] not in gone:
                key = (group, element.get("name", ""))
                by_name.setdefault(key, []).append(element["id"])
    renames = {}
    for group in ELEMENT_GROUPS:
        for element in merged_model.get(group, []):
            found = by_name.get((group, element.get("name", "")), [])
            if element["id"] not in held and len(found) == 1:
                renames[element["id"]] = found[0]
    return renames


def section_model(valid_model: Mapping[str, Any], ids: Sequence[str]) -> dict[str, Any]:
    """What of ``valid_model`` one section call of ``assert`` reads:
    the elements of ``ids``, all zones, the flows between those elements,
    and the assumptions on what it holds (ruling 1 of step c of #2804). The
    resolver still checks each ID against the whole model."""
    held = set(ids)
    zones = [b["id"] for b in valid_model.get("trust_boundaries", [])]
    named = held | set(zones)
    view = dict(valid_model)
    for group in ZONED_GROUPS:
        view[group] = [e for e in valid_model.get(group, []) if e["id"] in held]
    view["data_flows"] = [
        flow
        for flow in valid_model.get("data_flows", [])
        if flow["id"] in held or {flow["source"], flow["destination"]} <= held
    ]
    kept = dumped_ids(view) | named
    view["assumptions"] = [
        a for a in valid_model.get("assumptions", []) if a["element_id"] in kept
    ]
    return view


def _capabilities_node(
    frameworks: Sequence[FrameworkName],
    prompt_loader: MarkdownLoader,
    resolve_model: ModelResolver,
    resolve_sampling: SamplingResolver,
    *,
    linked: bool,
) -> LlmAgent:
    """The capability reader: the sources in, the capabilities they state out.
    Its schema holds the keys that ``frameworks``, the selection of the graph,
    reads (ADR 0182, rule 4).

    In a ``linked`` job the Sources can hold the submitter's answers, and a row
    that quotes one is dropped. So that reader gets
    :data:`~katra.graph_state.STATE_SUBMITTED_TEXT`."""
    instruction = compose_capabilities_prompt(prompt_loader)
    if linked:
        instruction = instruction.replace(
            f"{{{STATE_INPUT_TEXT}}}", f"{{{STATE_SUBMITTED_TEXT}}}"
        )
    return _llm_node(
        name=CAPABILITIES_NODE,
        tier_node=_SHARED_TIER_NODES[CAPABILITIES_NODE],
        instruction=instruction,
        output_schema=reading_schema(vocabulary(frameworks).capabilities),
        output_key=STATE_CAPABILITY_READING,
        resolve_model=resolve_model,
        resolve_sampling=resolve_sampling,
    )


def _unread_node_func(keys: GraphKeys) -> Callable[..., Any]:
    """Render the capability table of a Linked Job, from the keys that no
    reader of its assessment was asked for."""

    def unread(ctx) -> dict[str, int]:
        state = keys.state(ctx)
        asked = STATE_UNREAD_CAPABILITIES.of(state)
        assert asked is not None, "a Linked Job seeds the keys that it reads"
        state.prompt(STATE_CAPABILITY_TABLE, render_capabilities(asked))
        return {"unread": len(asked)}

    return unread


def _stated_node_func(
    keys: GraphKeys, frameworks: Sequence[FrameworkName]
) -> Callable[..., Any]:
    """Write the reader's checked rows into the **Valid System Model**.

    It runs right behind the reader, ahead of every node that reads the valid
    model, so a pause, its early questions and ``prepare`` all read the
    capabilities the sources state. The rows are checked here, in ``stated``,
    and nowhere else
    (:func:`~katra.capability_reader.with_stated_capabilities`).
    """

    def stated(valid_model: dict, ctx, source_texts: dict | None = None) -> dict:
        state = keys.state(ctx)
        reading = STATE_CAPABILITY_READING.of(state)
        if reading is None:
            raise SilentNodeError(
                f"nothing was written to {STATE_CAPABILITY_READING!r}, so the"
                " capability reader this deployment selected never ran."
                f" {_SILENT_HINT}",
                CAPABILITIES_NODE,
            )
        model = SystemModel.model_validate(valid_model)
        unread = STATE_UNREAD_CAPABILITIES.of(state)
        updated = with_stated_capabilities(
            model,
            CapabilityReading.model_validate(reading),
            seeded_source_texts(source_texts),
            vocabulary(frameworks).capabilities if unread is None else unread,
        )
        state.put(STATE_VALID_MODEL, updated.model_dump(mode="json"))
        return {"stated": len(updated.capabilities) - len(model.capabilities)}

    return stated


def _read_model_node_func(keys: GraphKeys) -> Callable[..., Any]:
    """Render the model for the assertion node, and nothing else.

    A rendered key is written by the node that derives it, so the assertion
    graph derives its own rather than taking bytes from its driver. It renders
    through :func:`render_model`, which ``prepare`` also calls, so the two
    graphs show one model one way. On a production graph that carries the
    pass this node sits between the validity gate and ``prepare``, and
    ``prepare`` renders the same value through the same function again, so
    the key holds one spelling whichever node wrote it last.
    """

    def read(valid_model: dict, ctx) -> dict[str, Any]:
        keys.state(ctx).prompt(STATE_SYSTEM_MODEL, render_model(valid_model))
        return {"elements": len(valid_model.get("data_flows", []))}

    return read


def analyze_instruction(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    package: FrameworkPackage,
    lane: Lane,
) -> str:
    """One lane agent's full instruction, with the per-lane names resolved.

    The skills are the *package's* — its lane skill and, where its record grades
    harm, its severity rubric — and the prompt is the service's shared
    ``analyze.md`` plus that lane's own exemplars.

    The placeholder substitutions happen here rather than in ADK, for one
    reason: a framework's lane agents run in parallel against a single session
    state, which cannot hold N different values for one key. So ``{candidates}``
    becomes *the name of this lane's state key* and what ADK templates at run
    time is ``{candidates_stride_spoofing}`` — one prompt file, one binding set
    per lane, no lane reading another's leads.

    Which placeholder becomes which key is
    :attr:`~katra.graph_state.Lane.prompt_bindings`, read from the same
    :data:`~katra.graph_state.LANE_ARTIFACTS` that :meth:`~katra.graph_state.Lane.state`
    writes by. The job-varying placeholders stay for ADK to template.
    """
    skills = compose_lane_skills(package_loader, package, lane.lane)
    prompt = compose_analyze_prompt(prompt_loader, package_loader, lane.lane)
    for placeholder, binding in lane.prompt_bindings.items():
        prompt = prompt.replace(f"{{{placeholder}}}", binding)
    return node_instruction(skills, prompt)


def lane_callback(
    keys: GraphKeys,
    nodes: FrameworkNodes,
    lane: Lane,
    template: str,
    closing: str | None,
) -> Callable[..., Any]:
    """The model callback of a lane agent: each of its calls, in a place of the
    job (:func:`~katra.batch_calls.job_places`).

    A lane with at most one target batch sends the request that ADK built, in
    one place (:func:`~katra.batch_calls.placed_answer`). Otherwise the calls
    of the target batches (:func:`~katra.target_batches.batch_requests`) run
    in parallel, each in a place, and code joins the proposals in batch
    order. Each proposal that names a target of
    another batch and none of its own is parked on
    :attr:`~katra.graph_state.Lane.strays_key` as a mark. A call whose answer holds no
    text makes the lane answer with no text, so the lane fails as a lane whose one call
    wrote nothing does.
    """
    package = nodes.package
    schema = nodes.schemas.lane_proposals(lane.lane)

    async def callback(callback_context: Any, llm_request: Any) -> LlmResponse:
        state = keys.state(callback_context)
        # The lane targets read only the element nodes, so the graph reads no
        # catalog.
        graph = RecordGraph.of_projected(
            SystemModel.model_validate(STATE_VALID_MODEL.of(state)), None
        )
        candidate_sets = nodes.parked(PARKED_CANDIDATE_SETS).of(state)
        assert candidate_sets is not None, "prepare parks it for each run route"
        candidate_set = CandidateSet.model_validate(candidate_sets[lane.lane])
        batches, requests = batch_requests(
            package,
            graph,
            lane.lane,
            lane.key("candidates"),
            candidate_set,
            llm_request.contents[-1],
            closing,
        )
        if not requests:
            return await placed_answer(callback_context, llm_request)
        answers, responses = await batch_answers(
            callback_context,
            llm_request,
            template,
            requests,
            proposals_reader(schema),
        )
        if (silent := silent_answer(responses)) is not None:
            return silent
        kept, strays = joined_proposals(
            package.name, lane.lane, batches, answers, candidate_set
        )
        state.put(lane.strays_key, [stray.model_dump(mode="json") for stray in strays])
        return one_answer(kept, responses)

    return callback


def critic_callback(
    keys: GraphKeys, nodes: FrameworkNodes, template: str
) -> Callable[..., Any]:
    """The model callback of a critic node: one call for each batch of drafts.

    The batches are those of the round that ``merge`` parked
    (:func:`~katra.critic_round.critic_requests`), and the answers join in
    draft order (:func:`_joined_answer`).
    """

    async def callback(callback_context: Any, llm_request: Any) -> LlmResponse:
        state, critic_round = _session_round(keys, nodes, callback_context)
        answers, responses = await batch_answers(
            callback_context,
            llm_request,
            template,
            critic_requests(nodes, critic_round),
            rulings_reader(nodes.schemas.rulings),
        )
        joined = critic_round.joined(answers)
        return _joined_answer(state, nodes, critic_round, joined, responses)

    return callback


def recritic_callback(
    keys: GraphKeys, nodes: FrameworkNodes, template: str
) -> Callable[..., Any]:
    """The model callback of a re-ask node: one call for each batch that did not
    reconcile.

    The first look parked the first pass on ``reviewed`` and routed here, so
    the round's :class:`~katra.critic_round.Reask` over it names each problem
    (:func:`~katra.critic_round.recritic_requests`). A batch with no problem
    makes no call and answers nothing, so the second look keeps its first
    rulings.
    """

    async def callback(callback_context: Any, llm_request: Any) -> LlmResponse:
        state, critic_round = _session_round(keys, nodes, callback_context)
        reask = _first_reask(critic_round, nodes.parked(PARKED_REVIEWED).of(state))
        requests = recritic_requests(nodes, critic_round, reask)
        replies, responses = await batch_answers(
            callback_context,
            llm_request,
            template,
            list(requests.values()),
            rulings_reader(nodes.schemas.rulings),
        )
        joined = critic_round.joined_replies(dict(zip(requests, replies, strict=True)))
        return _joined_answer(state, nodes, critic_round, joined, responses)

    return callback


def _first_reask(critic_round: CriticRound, reviewed: object) -> Reask:
    """The re-ask of the first pass that ``reviewed`` holds.

    The router took the ``revise`` edge on this same pass, so the round's
    first look over it is a re-ask.
    """
    outcome = critic_round.first(claims_of(reviewed))
    if isinstance(outcome, Reask):
        return outcome
    raise AssertionError("the re-ask reached on a reconciled first pass")


def _session_round(
    keys: GraphKeys, nodes: FrameworkNodes, callback_context: Any
) -> tuple[SessionState, CriticRound]:
    """A review callback's state and the round its ``merge`` node parked."""
    state = keys.state(callback_context)
    model = SystemModel.model_validate(STATE_VALID_MODEL.of(state))
    return state, _parked_round(state, typed_graph(state, model), nodes)


def _joined_answer(
    state: SessionState,
    nodes: FrameworkNodes,
    critic_round: CriticRound,
    joined: tuple[list[Any], list[UnreconciledRuling]],
    responses: Sequence[LlmResponse],
) -> LlmResponse:
    """The joined rulings as the node's one answer, with a mark for each stray.

    A ruling on a draft of another batch left the set
    (:meth:`~katra.critic_round.CriticRound.joined`), and its mark joins this
    framework's marks, which the router records onto.
    """
    rulings, strays = joined
    if strays:
        marks = critic_round.marks
        _put_unreconciled(state, nodes, marks, [*marks.unreconciled_rulings, *strays])
    return one_answer(rulings, responses)


def _put_unreconciled(
    state: SessionState,
    nodes: FrameworkNodes,
    marks: AnalysisMarks,
    unreconciled: list[UnreconciledRuling],
) -> None:
    """Park ``marks`` with ``unreconciled`` as its unreconciled rulings."""
    state.put(
        nodes.parked(PARKED_MARKS),
        marks.model_copy(update={"unreconciled_rulings": unreconciled}).model_dump(
            mode="json"
        ),
    )


@dataclass(frozen=True)
class _FrameworkSubgraph:
    """One framework's built nodes, and the edges that wire them.

    The topology below ``prepare`` is the same shape for every framework — fan
    out to the lanes, join, merge, critic, route, one bounded re-ask, look again
    — so it is built once here and instantiated per selection. Holding the built
    nodes together is what lets :func:`build_pipeline` name the edges without
    re-deriving a single node name. ``merge`` routes around the critic when
    the lanes drafted nothing (:data:`ROUTE_SETTLED`), straight to ``router``.
    """

    nodes: FrameworkNodes
    agents: tuple[LlmAgent, ...]
    critic: LlmAgent
    recritic: LlmAgent
    join: JoinNode
    merge: FunctionNode
    router: FunctionNode
    rereview: FunctionNode
    critic_failed: FunctionNode

    @property
    def llm_nodes(self) -> tuple[LlmAgent, ...]:
        return (*self.agents, self.critic, self.recritic)

    def edges(self, assemble: FunctionNode) -> list[tuple[Any, ...]]:
        """This framework's own edges, converging on the one shared assemble node."""
        return [
            *((agent, self.join) for agent in self.agents),
            (self.join, self.merge),
            (self.merge, {ROUTE_REVIEW: self.critic, ROUTE_SETTLED: self.router}),
            (self.critic, self.router),
            (self.router, {ROUTE_ACCEPT: assemble, ROUTE_REVISE: self.recritic}),
            (self.recritic, self.rereview),
            (
                self.rereview,
                {ROUTE_ACCEPT: assemble, ROUTE_REVISE: self.critic_failed},
            ),
        ]


def _framework_subgraph(
    nodes: FrameworkNodes,
    *,
    keys: GraphKeys,
    prompt_loader: MarkdownLoader,
    package_loader: MarkdownLoader,
    tier_nodes: Mapping[str, str],
    resolve_model: ModelResolver,
    resolve_sampling: SamplingResolver,
) -> _FrameworkSubgraph:
    """Build one framework's lane agents, critic, re-ask and four function nodes."""
    package = nodes.package
    schemas = nodes.schemas
    reviewed_key = nodes.parked(PARKED_REVIEWED)
    critic_template = critic_instruction(package_loader, prompt_loader, nodes)
    recritic_template = recritic_instruction(package_loader, prompt_loader, nodes)

    def merge(valid_model: dict, ctx, source_texts: dict | None = None) -> Event:
        return merge_drafts(valid_model, ctx, keys, nodes, source_texts)

    def route(valid_model: dict, ctx) -> Event:
        return route_review(valid_model, ctx, keys, nodes)

    def failed(valid_model: dict, ctx) -> dict:
        return fail_review(valid_model, ctx, keys, nodes)

    closing = lane_closing(package_loader, package.name)

    def lane_agent(lane: Lane) -> LlmAgent:
        instruction = analyze_instruction(package_loader, prompt_loader, package, lane)
        return _llm_node(
            name=lane.node_name,
            tier_node=tier_nodes[lane.node_name],
            instruction=instruction,
            output_schema=schemas.lane_proposals(lane.lane),
            output_key=lane.drafts_key,
            resolve_model=resolve_model,
            resolve_sampling=resolve_sampling,
            closing=closing,
            idle=(keys, nodes.parked(PARKED_IDLE_LANES), lane.lane),
            answer=lane_callback(keys, nodes, lane, instruction, closing),
        )

    return _FrameworkSubgraph(
        nodes=nodes,
        agents=tuple(lane_agent(lane) for lane in nodes.lanes),
        critic=_llm_node(
            name=nodes.node(CRITIC_ROLE),
            tier_node=tier_nodes[nodes.node(CRITIC_ROLE)],
            instruction=critic_template,
            output_schema=schemas.rulings,
            output_key=reviewed_key,
            resolve_model=resolve_model,
            resolve_sampling=resolve_sampling,
            answer=critic_callback(keys, nodes, critic_template),
        ),
        recritic=_llm_node(
            name=nodes.node(RECRITIC_ROLE),
            tier_node=tier_nodes[nodes.node(RECRITIC_ROLE)],
            instruction=recritic_template,
            output_schema=schemas.rulings,
            output_key=reviewed_key,
            resolve_model=resolve_model,
            resolve_sampling=resolve_sampling,
            answer=recritic_callback(keys, nodes, recritic_template),
        ),
        join=JoinNode(name=nodes.node(JOIN_ROLE)),
        merge=_node(merge, nodes.node(MERGE_ROLE)),
        router=_node(route, nodes.node(ROUTER_ROLE)),
        rereview=_node(route, nodes.node(REREVIEW_ROLE)),
        critic_failed=_node(failed, nodes.node(CRITIC_FAILED_ROLE)),
    )


#: The name of the workflow that :func:`build_pipeline` returns.
PIPELINE_NAME = "analysis_pipeline"


def build_pipeline(
    *,
    prompt_loader: MarkdownLoader,
    domain_loader: MarkdownLoader,
    package_loaders: Mapping[FrameworkName, MarkdownLoader],
    binding: NodeBinding,
    frameworks: Sequence[FrameworkName],
    entry: Entry,
    assertions: bool,
    capability_reader: bool,
) -> Pipeline:
    """Wire the whole graph: prompts, skills, and models onto the topology.

    ``frameworks`` is the selection this graph runs, in the order the report's
    blocks will carry. **A graph is built for one selection**, because the nodes,
    the state keys and the instruction digest are all functions of it: a graph
    carrying nodes a job did not select would leave them unfired and their keys
    unwritten, and the envelope's own check that the blocks answer the job's
    framework list in order would have nothing to answer with. A deployment
    serving several selections builds several pipelines.

    ``binding`` is everything an LLM node runs on — which model, which tier's
    decoding params, and the per-request deadline — as one value, because two
    of its fields are views of the same
    :class:`~katra.sampling.SamplingConfig` and sourcing them from
    different ones would leave every node running on params the report does not
    attest to. See :class:`~katra.binding.NodeBinding`.

    The loaders are the three roots this architecture has: ``prompts/`` for the
    shared bodies, ``domains/`` for the packs, and one per package rooted at
    ``frameworks/<name>/``. A deployment that redirects
    ``KATRA_FRAMEWORKS_DIR`` redirects the third and neither of the others.

    ``entry`` selects where the graph starts. ``"extract"`` is production and
    the end-to-end eval mode. ``"prepare"`` is the **analysis** eval mode: a
    blessed System Model is seeded at :data:`~katra.graph_state.STATE_VALID_MODEL` and
    the extraction half is left out entirely, so claim numbers are attributable to
    the lane agents and critics rather than to an element ``extract`` never
    produced. It is a parameter here, not a second topology in the eval tree,
    because two definitions of the same graph drift.

    ``assertions`` puts the ``assert`` node into a graph that prepares, between
    the validity gate and ``prepare``: the **Valid System Model** is rendered,
    the node proposes what the sources state about it, and ``prepare``
    resolves the proposal into the catalog every lane selects from. It is a
    property of the deployment (``KATRA_ASSERTIONS``), because a report with
    the pass and one without are compared with everything else held fixed, and
    it is refused on an entry that never prepares, because a pass nothing reads
    would spend a submitter's money.

    ``capability_reader`` puts the ``capabilities`` node and the node that
    writes its checked rows right behind the validity gate, ahead of the
    assertion pass (ADR 0086). In the graph of a **Linked Job** it sits ahead
    of ``prepare``, behind the node that renders its table. It is refused on
    each other entry that does not extract a model, and on a selection whose
    frameworks read no capability, for the same reason.
    """
    if entry not in (
        ENTRY_EXTRACT,
        ENTRY_PREPARE,
        ENTRY_EXTRACT_ONLY,
        ENTRY_ASSERT_ONLY,
        ENTRY_HEAD_ONLY,
        ENTRY_RESUME,
        ENTRY_LINKED,
    ):
        raise ValueError(f"unknown graph entry point: {entry!r}")
    if entry in SEEDED_ENTRIES and assertions:
        raise ValueError(
            "a resumed job reads the catalog its parent job built, so it runs no"
            " assertion pass"
        )
    extracts = entry in EXTRACTING_ENTRIES
    # Whether this graph runs the lanes. The head-only entry stops at the
    # catalog, so it builds no ``prepare``, no fan-out and no framework
    # subgraph — and every node below that line is absent rather than unfired.
    analyses = entry != ENTRY_HEAD_ONLY
    if assertions and entry not in CATALOGUING_ENTRIES:
        raise ValueError(
            f"entry {entry!r} ends in no catalog, so nothing would read"
            " an assertion pass"
        )
    if not frameworks:
        raise ValueError("a graph must be built for at least one framework")
    if capability_reader and entry not in READING_ENTRIES:
        raise ValueError(
            f"entry {entry!r} extracts no model to pass on, so nothing would read"
            " a capability reader"
        )
    if capability_reader and not reads_capabilities(frameworks):
        raise ValueError(
            "no selected framework applies its units by a rule over capabilities,"
            " so nothing would read a capability reader"
        )

    resolve_model = binding.resolve_model
    resolve_sampling = binding.resolve_sampling
    tier_nodes = tier_node_by_graph_node(frameworks)

    def pipeline(workflow: Workflow, llm_nodes: list[LlmAgent]) -> Pipeline:
        """The metadata every entry shape attests to, composed once."""
        sizes = instruction_sizes(llm_nodes)
        batch_texts = batch_instructions(prompt_loader, llm_nodes, frameworks)
        return Pipeline(
            workflow=workflow,
            node_models={node.name: _model_name(node.model) for node in llm_nodes},
            tier_sampling=dict(binding.tier_sampling),
            node_sampling=_node_sampling(llm_nodes, resolve_sampling, tier_nodes),
            instruction_sha256=instruction_digest(llm_nodes, batch_texts, frameworks),
            node_instructions=sizes,
            prompt_bounds=_prompt_bounds(sizes, binding, tier_nodes, batch_texts),
            frameworks=tuple(frameworks),
            tier_nodes=tier_nodes,
            node_bindings={
                node.name: binding.binding_of(tier_nodes[node.name])
                for node in llm_nodes
            },
            review_independence=binding.review_independence,
            extracts=extracts,
        )

    keys = GraphKeys.of(frameworks)
    if entry == ENTRY_EXTRACT_ONLY:
        extract = _extract_node(
            keys,
            prompt_loader,
            resolve_model,
            resolve_sampling,
            _input_limit(binding, _SHARED_TIER_NODES[EXTRACT_NODE]),
        )
        return pipeline(
            Workflow(name=PIPELINE_NAME, edges=[(START, extract)]), [extract]
        )

    if entry == ENTRY_ASSERT_ONLY:
        read = _node(_read_model_node_func(keys), READ_MODEL_NODE)
        catalog = _assert_node(
            keys, frameworks, prompt_loader, resolve_model, resolve_sampling
        )
        return pipeline(
            Workflow(name=PIPELINE_NAME, edges=[(START, read, catalog)]), [catalog]
        )

    # The tail: the analysing graph's ``prepare`` and its fan-out, or the one
    # terminal node that resolves the catalog and stops. Named once, so every
    # edge that carries a valid model is written once whichever graph this is.
    subgraphs: list[_FrameworkSubgraph] = []
    assemble = None
    if analyses:
        disclaimers = {
            framework: package_loaders[framework].load(DISCLAIMER_DOC).strip()
            for framework in frameworks
        }
        # A resumed job carries no assertion pass, and its ``prepare`` reads
        # the catalog its parent built where one was seeded, and none where the
        # parent built none.
        tail: Any = prepare_node(
            keys,
            frameworks,
            domain_loader,
            package_loaders,
            SEEDED if entry in SEEDED_ENTRIES else assertions,
        )
        assemble = _node(
            _assemble_node_func(keys, frameworks, disclaimers), ASSEMBLE_NODE
        )
        subgraphs = [
            _framework_subgraph(
                FrameworkNodes(framework),
                keys=keys,
                prompt_loader=prompt_loader,
                package_loader=package_loaders[framework],
                tier_nodes=tier_nodes,
                resolve_model=resolve_model,
                resolve_sampling=resolve_sampling,
            )
            for framework in frameworks
        ]
    elif assertions:
        tail = _node(_catalog_node_func(keys, frameworks), CATALOG_NODE)
    else:
        tail = _node(_pause, PAUSE_NODE)
    # Where the valid model goes next: straight to ``prepare``, or through the
    # assertion pass first. One name for both, so the three edges that carry
    # a valid model are written once whichever graph this is.
    # What sits between the validity gate and ``prepare``, in the order a valid
    # model passes through it. Each pass names its own head and its own tail, so
    # a graph carrying both chains them and one carrying neither goes straight
    # to ``prepare``; the three edges that carry a valid model are written once
    # whichever graph this is.
    assertion_nodes: list[LlmAgent] = []
    passes: list[tuple[Any, list[Any]]] = []
    if capability_reader:
        reader = _capabilities_node(
            frameworks,
            prompt_loader,
            resolve_model,
            resolve_sampling,
            linked=entry == ENTRY_LINKED,
        )
        stated = _node(_stated_node_func(keys, frameworks), STATED_NODE)
        assertion_nodes.append(reader)
        reading = [reader, stated]
        if entry == ENTRY_LINKED:
            reading.insert(0, _node(_unread_node_func(keys), UNREAD_NODE))
        passes.append((reading[0], reading))
    if assertions:
        read = _node(_read_model_node_func(keys), READ_MODEL_NODE)
        assert_node = _assert_node(
            keys, frameworks, prompt_loader, resolve_model, resolve_sampling
        )
        assertion_nodes.append(assert_node)
        passes.append((read, [read, assert_node]))
    chain = [node for _, nodes in passes for node in nodes]
    pass_edges: list[tuple[Any, ...]] = [(*chain, tail)] if chain else []
    first = passes[0][0] if passes else tail

    extraction_nodes: list[LlmAgent] = []
    if extracts:
        extract = _extract_node(
            keys,
            prompt_loader,
            resolve_model,
            resolve_sampling,
            _input_limit(binding, _SHARED_TIER_NODES[EXTRACT_NODE]),
        )
        repair = _llm_node(
            name=REPAIR_NODE,
            tier_node=_SHARED_TIER_NODES[REPAIR_NODE],
            instruction=compose_repair_prompt(prompt_loader),
            output_schema=EmittedSystemModel,
            output_key=STATE_EXTRACTED_MODEL,
            resolve_model=resolve_model,
            resolve_sampling=resolve_sampling,
        )
        validate = _node(_validate_node_func(keys, frameworks), VALIDATE_NODE)
        revalidate = _node(_validate_node_func(keys, frameworks), REVALIDATE_NODE)
        reject = _node(_reject_node_func(keys), REJECT_NODE)
        extraction_nodes = [extract, repair]
        # ``list[tuple[Any, ...]]`` because ADK does not export the alias for
        # a chain element, and a routing-map literal only infers its declared
        # key type under an expected type -- which a bare local has none of.
        head_edges: list[tuple[Any, ...]] = [
            (START, extract, validate),
            (validate, {ROUTE_VALID: first, ROUTE_INVALID: repair}),
            (repair, revalidate),
            (revalidate, {ROUTE_VALID: first, ROUTE_INVALID: reject}),
        ]
    else:
        head_edges = [(START, first)]

    # The fan-out is routed rather than unconditional, which is the whole of the
    # run-time precondition gate's topology: ``prepare`` emits one route per
    # selected framework, and ADK fires every edge matching any of them. A
    # framework that satisfies its precondition takes ``run`` to its own lane
    # agents; one that does not takes ``skip`` to ``assemble``, so its block is
    # built and no lane of it ever runs.
    fan_out: dict[Any, Any] = {}
    for sub in subgraphs:
        fan_out[sub.nodes.run_route] = sub.agents
        fan_out[sub.nodes.skip_route] = assemble
    analysis_edges: list[tuple[Any, ...]] = []
    if assemble is not None:
        analysis_edges = [
            (tail, fan_out),
            *(edge for sub in subgraphs for edge in sub.edges(assemble)),
        ]
    workflow = Workflow(
        name=PIPELINE_NAME,
        edges=[*head_edges, *pass_edges, *analysis_edges],
    )
    llm_nodes = [
        *extraction_nodes,
        *assertion_nodes,
        *(node for sub in subgraphs for node in sub.llm_nodes),
    ]
    return pipeline(workflow, llm_nodes)


def _validate_node_func(
    keys: GraphKeys, frameworks: Sequence[FrameworkName]
) -> Callable[..., Any]:
    """The validity gate, with this graph's key families and its selection
    bound to it.

    ADK binds a FunctionNode's parameters from session state, so ``keys`` — a
    fact about the built graph rather than about the job — is closed over rather
    than declared. Both validate nodes share this function; what differs is
    where their ``invalid`` edge points.
    """

    def validate(
        ctx, extracted_model: dict | None = None, source_texts: dict | None = None
    ) -> Event:
        return validate_extraction(ctx, keys, frameworks, extracted_model, source_texts)

    return validate


def _reject_node_func(keys: GraphKeys) -> Callable[..., Any]:
    """The terminal rejection node, with this graph's key families bound to it."""

    def reject(validation_issues: str, ctx) -> dict[str, Any]:
        return reject_model(validation_issues, ctx, keys)

    return reject


def _assemble_node_func(
    keys: GraphKeys,
    frameworks: Sequence[FrameworkName],
    disclaimers: Mapping[FrameworkName, str],
) -> Callable[..., Any]:
    """The ``assemble`` node, with everything that is not the job bound to it."""

    def assemble(valid_model: dict, ctx, domain_packs: list | None = None):
        return assemble_report(
            valid_model, ctx, keys, frameworks, disclaimers, domain_packs
        )

    return assemble


def _model_name(model: str | BaseLlm) -> str:
    """The model string to record, however the node was bound to it."""
    return model if isinstance(model, str) else model.model


@dataclass(frozen=True)
class InstructionSize:
    """What one LLM node was told, as a size and its own digest.

    The pipeline-wide :func:`instruction_digest` answers *did anything change*.
    For an instruction, this answers *which node, and by how much* — the
    two questions a reader comparing two sweeps across a prompt edit actually
    has, and the second one no hash can answer.

    ``tokens`` uses the same coarse estimator the caps are written in
    (:func:`~katra.markdown_loader.estimate_tokens`), so a number here
    and a number in ``TOKEN_CAPS`` are in one unit. It is the *composed* node
    instruction — skills then prompt, placeholders unexpanded — so it is larger
    than any one file's cap and is not compared against one.
    """

    tokens: int
    sha256: str
    #: The instruction's UTF-8 bytes, which the admission counts as tokens
    #: (ADR 0156).
    bytes: int


def instruction_sizes(llm_nodes: Sequence[LlmAgent]) -> dict[str, InstructionSize]:
    """Every LLM node's instruction, measured and digested, keyed by node name.

    Folded here, off the same ``llm_nodes`` list :func:`instruction_digest`
    hashes, so the per-node record and the pipeline-wide hash cannot describe
    different instructions. The hash also holds each output schema, and this
    record does not. Build time, with the job-varying ``{placeholders}`` still
    unexpanded, so it carries no submitter bytes for the same reason the digest
    carries none.
    """
    sizes: dict[str, InstructionSize] = {}
    for node in llm_nodes:
        if not isinstance(node.instruction, str):
            # ADK also accepts a callable that composes the instruction per
            # request. Nothing here builds one, and measuring a node that did
            # would silently report the size of no text at all, so this refuses
            # rather than returns a number that means nothing.
            raise TypeError(f"node {node.name!r} carries a computed instruction")
        sizes[node.name] = InstructionSize(
            tokens=estimate_tokens(node.instruction),
            sha256=text_digest(node.instruction),
            bytes=len(node.instruction.encode()),
        )
    return sizes


class BatchedNode(NamedTuple):
    """One model node that makes one call for each batch: the most entries one
    call reads, and the most calls the node makes in one job."""

    size: int
    calls: int


def batched_nodes() -> dict[str, BatchedNode]:
    """Each node that makes one call for each batch.

    The critic and the re-ask of each package, each lane of a package with
    target batches, and ``extract`` and ``assert``, which answer a diagram job
    in batches of parts (ADR 0173) and a large text in sections (ADR 0174).
    The digest holds each batch size, and the admission counts each node's most
    calls.
    """
    review = {
        FrameworkNodes(name).node(role): BatchedNode(
            package.critic_batch_size, MAX_CRITIC_BATCHES
        )
        for name, package in PACKAGES.items()
        for role in (CRITIC_ROLE, RECRITIC_ROLE)
    }
    lanes = {
        lane.node_name: BatchedNode(size, lane_calls(package_for(name)))
        for name, size in target_batch_sizes().items()
        for lane in FrameworkNodes(name).lanes
    }
    sectioned: dict[str, BatchedNode] = {
        EXTRACT_NODE: BatchedNode(
            diagram_model.DIAGRAM_BATCH_PARTS, sections.extract_calls()
        ),
        # One section call for each section, and one for the diagrams.
        ASSERT_NODE: BatchedNode(1, sections.assert_calls()),
    }
    return {**review, **lanes, **sectioned}


def _input_limit(binding: NodeBinding, tier_node: str) -> int | None:
    """The input tokens that the model of ``tier_node`` reads beside the
    output that the node asks for, or ``None`` where litellm's table does not
    hold the model: a vendor can count both against one context window."""
    limit = binding.input_limit_of(tier_node)
    output = binding.resolve_sampling(tier_node).max_output_tokens or 0
    return None if limit is None else limit - output


def _prompt_bounds(
    sizes: Mapping[str, InstructionSize],
    binding: NodeBinding,
    tier_nodes: Mapping[str, str],
    batch_instructions: Mapping[str, Mapping[str, str]],
) -> PromptBounds:
    """Each LLM node's binding, instruction bytes and input limit, by node.

    The input limit is the model's, less the output that the node asks for,
    because a vendor can count both against one context window. A node in
    batches sends its instruction once for each batch, so it counts its most
    calls. ``extract`` carries its batch instruction beside its own
    (:func:`batch_instructions`).
    """
    batched = batched_nodes()
    nodes = {}
    for name, size in sizes.items():
        tier_node = tier_nodes[name]
        nodes[name] = NodePrompt(
            binding=binding.binding_of(tier_node),
            instruction_bytes=size.bytes,
            batch_instruction_bytes=max(
                (
                    len(text.encode())
                    for text in batch_instructions.get(name, {}).values()
                ),
                default=0,
            ),
            input_limit=_input_limit(binding, tier_node),
            calls=batched[name].calls if name in batched else 1,
        )
    return PromptBounds(nodes=nodes)


def batch_instructions(
    prompt_loader: MarkdownLoader,
    llm_nodes: Sequence[LlmAgent],
    frameworks: Sequence[FrameworkName],
) -> dict[str, dict[str, str]]:
    """The batch instructions of each node that has some beside its own, by
    node name and then by the call: ``extract``, whose diagram batches (ADR
    0173), sections and join (ADR 0174) each send their own, and ``assert``,
    whose section calls each send theirs. The digest
    hashes each, and the admission counts the longest instruction of the node
    for each of its calls."""
    names = {node.name for node in llm_nodes}
    held: dict[str, dict[str, str]] = {}
    if EXTRACT_NODE in names:
        held[EXTRACT_NODE] = {
            "diagram": compose_extract_diagram_prompt(prompt_loader),
            "section": compose_extract_section_prompt(prompt_loader),
            "join": compose_extract_join_prompt(prompt_loader),
        }
    if ASSERT_NODE in names:
        held[ASSERT_NODE] = {
            "section": compose_assert_section_prompt(
                prompt_loader, vocabulary(frameworks).predicates
            )
        }
    return held


def instruction_digest(
    llm_nodes: Sequence[LlmAgent],
    batch_instructions: Mapping[str, Mapping[str, str]],
    frameworks: Sequence[FrameworkName],
) -> str:
    """One hash over every LLM node's instruction and output schema, before any
    job reaches it.

    Digested at build time, with the job-varying ``{placeholders}`` still
    unexpanded — so this identifies the **repo-authored** text (prompts,
    category skills, the shared rubric, the critic's digest) and contains no
    submitter bytes at all. That is what makes it publishable beside a report:
    the input's own digest is ``input.source_sha256`` and stays separate,
    because "which instructions ran" and "which text was analysed" are
    different questions and a hash that mixed them could answer neither.

    Node names are part of the payload rather than only their text, so a
    swap that gave two nodes each other's instruction moves the hash. Sorted,
    because a dict ordering is not a fact about the graph.

    It is part of certification. The digest is one of the seven parts of the
    **Execution Identity**, so a prompt or schema edit re-baselines every
    blessed fingerprint, and runs read as uncertified until a sanctioned sweep blesses
    the new ones. The digest gates certification (#504): a run on edited
    prompts is not the run a deployment sanctioned, so it does not report as
    certified.

    **The digest covers each row that the job can show.** The capability
    reader's table is a ``{capability_table}`` placeholder, because a job
    leaves out what its statements already answer. Its rows are still
    repo-authored text, so the digest expands the placeholder with the row of
    each key that ``frameworks``, the selection of the graph, reads.
    So an edit to the meaning of such a key moves the hash.

    **The batch size of a node in batches is digested beside its
    instruction.** The size
    (:attr:`~katra.frameworks.FrameworkPackage.critic_batch_size`, or the size
    of :attr:`~katra.frameworks.FrameworkPackage.target_batches`) decides what
    each call of the node reads, so a change of a size moves the hash. The
    batch instruction of a node that has one (:func:`batch_instructions`) is
    digested beside it too.

    **The digest covers each output schema that a node sends** (ADR 0182, rule
    9): the schema of the node, and :class:`~katra.diagram_model.DiagramRows`,
    which the diagram batches of ``extract`` ask for. Each one is the text of
    :func:`~katra.provider.sent_schema` with its keys in order, because a model
    gets the properties in that order. The schema of the join
    (:meth:`~katra.merge.Assembly.join_schema`) stays out, because it holds the
    refs of one job.
    """
    full_table = render_capabilities(vocabulary(frameworks).capabilities)
    batched = batched_nodes()
    digested: dict[str, Any] = {}
    for node in llm_nodes:
        schemas: list[Any] = [node.output_schema]
        if node.name == EXTRACT_NODE:
            schemas.append(diagram_model.DiagramRows)
        digested[node.name] = {
            "instruction": str(node.instruction).replace(
                f"{{{STATE_CAPABILITY_TABLE}}}", full_table
            ),
            # Text, because ``sort_keys`` below also sorts a nested mapping.
            "schemas": [json.dumps(sent_schema(schema)) for schema in schemas],
        }
        if node.name in batched:
            digested[node.name]["batch_size"] = batched[node.name].size
        if node.name in batch_instructions:
            digested[node.name]["batch_instructions"] = dict(
                batch_instructions[node.name]
            )
    payload = json.dumps(digested, sort_keys=True, separators=(",", ":"))
    return text_digest(payload)


def _node_sampling(
    llm_nodes: Sequence[LlmAgent],
    resolve_sampling: SamplingResolver,
    tier_nodes: Mapping[str, str],
) -> dict[str, TierSampling]:
    """Each LLM node's resolved tier sampling, keyed by graph node name.

    The same ``resolve_sampling`` the graph binds onto the nodes themselves, so
    the params a node runs on and the params its fingerprint attests to can
    never describe different generations. The served model — the fingerprint's
    other half — is not known until the node answers, so the hash itself is
    computed per execution rather than here.
    """
    return {node.name: resolve_sampling(tier_nodes[node.name]) for node in llm_nodes}


def revise_rounds(
    node_runs: Sequence[NodeRun], frameworks: Sequence[FrameworkName]
) -> int:
    """How many times a critic was asked a second time, across the whole job.

    The graph's ``revise`` edge: a critic whose rulings do not reconcile with
    the drafts is re-asked once, bounded, and the re-ask is its own node. So the
    count is how many of those nodes ran, and a job that reconciled first time
    reports zero.

    Worth recording because it is the cheapest signal that a critic is
    struggling with a package's question -- a rate that climbs after a prompt
    edit says the edit made the ruling harder to give, which no other number in
    the report says.

    Node names are derived per framework rather than matched by prefix, so a
    package registered tomorrow is counted by the same line.
    """
    re_asks = {FrameworkNodes(name).node(RECRITIC_ROLE) for name in frameworks}
    return sum(1 for run in node_runs if run.node in re_asks)


def rejection_issues(rendered: str) -> list[ValidationIssue]:
    """Parse the rejection the graph parked in state back into issues."""
    return [
        ValidationIssue.model_validate(issue) for issue in json.loads(unfence(rendered))
    ]


@dataclass(frozen=True)
class Rejected:
    """The graph refused the input: no model ever passed the validity gate.

    Rejected, not *failed*. The input never became a valid System Model, which
    is the submitter's to fix, and the issues say what was wrong with it.
    """

    issues: list[ValidationIssue]


class GraphProducedNothing(RuntimeError):
    """The graph reached neither of its two terminal shapes.

    Ours to own: every path through the topology ends at ``assemble`` or at
    ``reject``, so a final state carrying neither is a defect in the graph
    rather than anything about the job. Each driver catches this and names the
    run it was driving.
    """


GraphResult = Analysis | Rejected


def paused_at(
    final_state: Mapping[str, Any],
) -> (
    tuple[
        SystemModel,
        AssertionRecord | None,
        list[UnbasedControl] | None,
        list[UnbasedAttribute] | None,
    ]
    | Rejected
):
    """What a head-only drive left: the valid model, its gated catalog and the
    gate's marks on the model.

    The catalog is ``None`` where the graph built no pass that makes one, and
    the marks are ``None`` where no gate read the sources.

    The reader of a run that stops after its assertion pass, as
    :func:`result_of` is the reader of one that analyses. A rejection is
    returned as :func:`result_of` returns it, because the validity gate ran
    first and refused.
    """
    rejection = STATE_REJECTION.of(final_state)
    if rejection is not None:
        return Rejected(issues=rejection_issues(rejection))
    model = STATE_VALID_MODEL.of(final_state)
    record = STATE_ASSERTION_CATALOG.of(final_state)
    if model is None:
        raise GraphProducedNothing(
            "a head-only drive left neither a rejection nor a model"
        )
    held = SystemModel.model_validate(model)
    return (
        held,
        None if record is None else AssertionRecord.model_validate(record),
        _flags_of(
            UnbasedControl,
            STATE_UNBASED_CONTROLS.of(final_state),
            held,
            control_flag_stated,
        ),
        _flags_of(
            UnbasedAttribute,
            STATE_UNBASED_ATTRIBUTES.of(final_state),
            held,
            attribute_flag_stated,
        ),
    )


def result_of(final_state: Mapping[str, Any]) -> GraphResult:
    """What a finished drive left behind, as one of the graph's two outcomes.

    The graph has two drivers — the service over a job, the eval harness over a
    corpus case — and neither reads the terminal keys itself. What differs
    between them is only what they *do* with a rejection, so that is what they
    keep; how a final state is read is here.
    """
    rejection = STATE_REJECTION.of(final_state)
    if rejection is not None:
        return Rejected(issues=rejection_issues(rejection))
    analysis = STATE_ANALYSIS.of(final_state)
    if analysis is None:
        raise GraphProducedNothing("graph produced neither an analysis nor a rejection")
    return Analysis.from_state(analysis)
