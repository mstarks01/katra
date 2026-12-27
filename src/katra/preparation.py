"""What ``prepare`` gives the lane agents, computed from the typed graph of a job.

:func:`derive_preparation` is a function of its arguments alone: it takes no
session, sets no deadline, routes nothing and reads no record of the job.
``prepare`` in :mod:`katra.graph` holds those effects, and it projects the
catalog into the model (ADR 0178). The text of the model and of its crossings is
here too, because each other reader shows a model that same text.

This module imports nothing from :mod:`katra.graph`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, get_args

from katra.candidates import CandidateSet, catalog_leads, generate_candidates
from katra.claims import FrameworkName, Ground
from katra.coverage import lane_scope
from katra.domains import select_domain_packs
from katra.evidence import render_catalog, render_element_roster
from katra.frameworks import PreconditionResult, run_precondition
from katra.graph_api import Crossing, SystemGraph, graph_element_nodes
from katra.graph_state import (
    STATE_BOUNDARY_CROSSINGS,
    STATE_DOMAIN_SKILLS,
    STATE_ELEMENT_ROSTER,
    STATE_EVIDENCE_CATALOG,
    STATE_SYSTEM_MODEL,
    FrameworkNodes,
    LaneArtifact,
    Retrieved,
)
from katra.knowledge import (
    MAX_CASES,
    MAX_NOTES,
    compose_cases,
    compose_notes,
    select_per_lane,
)
from katra.markdown_loader import MarkdownLoader
from katra.skills import compose_domain_skills
from katra.sources import render_fenced
from katra.system_model import CODE_RECORD_FIELDS, SourceField
from katra.target_batches import candidates_text

#: The fields stripped from the model rendered to every lane agent and every
#: critic: an element's citations, and the three quote fields of a capability
#: statement. They survive on STATE_VALID_MODEL, so the report still carries
#: them.
_SOURCE_FIELDS: tuple[SourceField, ...] = get_args(SourceField)


def render_model(valid_model: dict) -> str:
    """The model as every agent reads it: stripped, then fenced.

    **The one reader of "what does the model look like to a model".** Two
    entries write :data:`~katra.graph_state.STATE_SYSTEM_MODEL` — ``prepare`` in the
    analysing graph and ``read`` in the assertion one — and they call this rather than
    each fencing a view of their own, so no agent can be shown a model another
    agent would not recognise.
    """
    return render_fenced(_without_source_fields(valid_model))


def render_crossings(graph: SystemGraph) -> str:
    """The boundary crossings of ``graph`` as every agent reads them, fenced like
    the model.

    Each crossing reads as the JSON form of
    :class:`~katra.system_model.BoundaryCrossing`: the Data Flow, the two
    zones, ``decided``, and each end whose zone an Assumption names, source
    first.
    """
    return render_fenced([_crossing_json(graph, found) for found in graph.crossings()])


def _crossing_json(graph: SystemGraph, found: Crossing) -> dict[str, Any]:
    """One crossing of ``graph`` in the JSON form of a Boundary Crossing."""
    ends = graph.flow_ends(found.flow_id)
    if ends is None:
        raise KeyError(f"no Data Flow {found.flow_id!r} for its crossing")
    assumed = (found.source_assumed, found.destination_assumed)
    return {
        "flow_id": found.flow_id,
        "source_zone": found.source_zone,
        "destination_zone": found.destination_zone,
        "decided": found.decided,
        "assumed_endpoints": [
            end for end, held in zip(ends, assumed, strict=True) if held
        ],
    }


def without_code_records(valid_model: dict) -> dict:
    """``valid_model`` without the records that code writes and that no model
    reads (:data:`~katra.system_model.CODE_RECORD_FIELDS`)."""
    return {
        key: value
        for key, value in valid_model.items()
        if key not in CODE_RECORD_FIELDS
    }


def _without_source_fields(valid_model: dict) -> dict:
    """The model as a reasoning view: every element's own quote removed.

    Two reasons, and the second is the one that matters. Once the full source
    text is in the same request as ``{input_text}``, an element's excerpt is a
    lossy duplicate of bytes already there. And leaving it in preserves exactly
    the failure finding-level attribution was written against — an agent
    reaching for the nearest excerpt instead of the span that actually
    triggered its finding. Removing the shortcut is stronger than wording
    against it, and it makes the two quotes structurally independent: an agent
    cannot align its quote to an element's excerpt because it can no longer see
    it. That disagreement is legitimate and ungoverned; the two spans are
    chosen by different readers from different views.

    Nothing is stranded. A quote ground must name its ``source_label``, and the
    label rides *inside* each fence by construction, so every label a job
    carries is visible in ``{input_text}``.

    ``notes`` is deliberately untouched: the prompt binds it as context for the
    needs-info question, and it is also what lets the critic recognise a quote
    lifted out of a note — a quote the ladder cannot tell from a legitimate one,
    because it *is* verbatim submitter text.

    ``excerpt_repairs`` goes too, for the first reason: it holds what an
    extraction wrote before the gate put the source's span in its place. So
    do ``dropped_stubs``, which names what no element of the model is, and
    ``stripped_stubs``, which holds what a section call wrote on a stub.

    The drawback: the bytes an agent saw are no longer the bytes the report
    carries.
    """
    stripped = without_code_records(valid_model)
    for collection, entries in stripped.items():
        if collection == "assumptions" or not isinstance(entries, list):
            continue
        stripped[collection] = [
            {
                field: value
                for field, value in element.items()
                if field not in _SOURCE_FIELDS
            }
            for element in entries
        ]
    return stripped


@dataclass(frozen=True)
class LaneInputs:
    """What one framework's lanes are given, and what the prepare node records."""

    #: Lane name -> the four rendered artifacts, keyed by placeholder.
    artifacts: Mapping[str, Mapping[LaneArtifact, str]]
    candidates: Mapping[str, CandidateSet]
    ruled_out: Mapping[str, str]
    ruled_in: Mapping[str, str]
    idle_lanes: list[str]
    retrieved: tuple[str, ...]


def framework_lane_inputs(
    nodes: FrameworkNodes,
    graph: SystemGraph,
    options: Mapping[str, object],
    loader: MarkdownLoader,
) -> LaneInputs:
    """Every lane's leads, scope, notes and prior cases, for one framework.

    ``graph`` is the typed graph of the model and of the catalog of the job.
    The Candidates, the record hooks of the package and the scope of a lane
    read it.

    **The one reader of what a lane is given.** The prepare node writes these to
    session state, and the eval harness's lane replay rebuilds a lane's leads
    from today's rules with it, so a replay that measures a rule change measures
    the lead the graph would send.
    """
    package = nodes.package
    candidates = generate_candidates(graph, package.lanes, package.rules)
    # Selected for every lane at once, because a lane's tie-break reads what
    # earlier lanes were sent: `select_per_lane` is the one reader of that
    # accumulation, so the offline coverage lint measures the selection this
    # job actually makes rather than a second spelling of it.
    fired_by_lane = [
        {candidate.rule_id for candidate in candidates[lane.lane].candidates}
        for lane in nodes.lanes
    ]
    notes_by_lane = select_per_lane(package.knowledge.notes, fired_by_lane, MAX_NOTES)
    cases_by_lane = select_per_lane(package.knowledge.cases, fired_by_lane, MAX_CASES)
    artifacts: dict[str, dict[LaneArtifact, str]] = {}
    retrieved: list[str] = []
    ruled_out: dict[str, str] = {}
    ruled_in: dict[str, str] = {}
    idle_lanes: list[str] = []
    applicability = package.record.applicability(graph, options)
    for position, lane in enumerate(nodes.lanes):
        candidate_set = candidates[lane.lane]
        # The package's own rules may rule a lane's units out of this model
        # before its agent runs; the agent is told, and the block's scope
        # carries them as not-applicable with the rule's reason.
        lane_ruled_out = package.record.ruled_out(graph, options, lane.lane)
        ruled_out.update(lane_ruled_out)
        lane_ruled_in = package.record.ruled_in(graph, options, lane.lane)
        ruled_in.update(lane_ruled_in)
        if package.record.idle(graph, options, lane.lane):
            idle_lanes.append(lane.lane)
        # Retrieval is by *fired* rule, so a lane that triggered nothing gets
        # nothing: the material follows the leads rather than the lane.
        notes = notes_by_lane[position]
        cases = cases_by_lane[position]
        # Keyed by the placeholder each fills, which is the vocabulary the
        # prompt file uses; the lane turns that into its own four state keys.
        artifacts[lane.lane] = {
            "candidates": candidates_text(candidate_set),
            "scope": lane_scope(
                lane.lane,
                package,
                graph,
                candidate_set,
                options,
                units=package.record.units_for(options, lane.lane) or (),
                ruled_out=tuple(lane_ruled_out),
                ruled_in=tuple(lane_ruled_in),
                applicability=applicability,
            ),
            "reference_notes": compose_notes(loader, notes),
            "prior_cases": compose_cases(loader, cases),
        }
        retrieved += [f"notes/{doc}" for doc in notes]
        retrieved += [f"cases/{doc}" for doc in cases]
    return LaneInputs(
        artifacts=artifacts,
        candidates=candidates,
        ruled_out=ruled_out,
        ruled_in=ruled_in,
        idle_lanes=idle_lanes,
        retrieved=tuple(retrieved),
    )


@dataclass(frozen=True)
class PreparedLanes:
    """What one framework's lanes read, and the record of what they were given."""

    inputs: LaneInputs
    retrieved: Retrieved


@dataclass(frozen=True)
class RecordInputs:
    """What the preparation reads of the assertion record of a job."""

    #: The typed graph of the model that the validity gate passed, with no
    #: catalog: what the rules read with no catalog, for ``catalog_leads``.
    unprojected: SystemGraph
    #: How many rows of the catalog that no answer superseded
    #: (:func:`~katra.assertions.unsuperseded`), as the disclosure of a Report
    #: counts them.
    counted: int
    #: How many rows the record refused.
    refused: int


@dataclass(frozen=True)
class PreparationInputs:
    """What :func:`derive_preparation` reads of one job.

    :func:`~katra.graph.preparation_inputs` builds it from the stored state of
    the run, and it runs the projection of the catalog once for the job.
    :func:`~katra.graph.prepare_analysis` writes the projected model back to
    the session.
    """

    #: The model that every reader takes from here on, in the form that the
    #: session holds, with the catalog projected in.
    valid_model: dict[str, Any]
    #: The typed graph of the job, over the extracted model and its catalog.
    graph: SystemGraph
    #: The Evidence Catalog of :attr:`graph`.
    evidence: Mapping[str, Ground]
    #: The parts of the assertion record, or ``None`` where no pass ran.
    record: RecordInputs | None


@dataclass(frozen=True)
class Preparation:
    """What ``prepare`` writes, before it writes any of it."""

    #: The typed graph of the job (:attr:`PreparationInputs.graph`).
    graph: SystemGraph
    #: Rendered state key -> the text the agents read there.
    rendered: Mapping[str, str]
    domain_packs: list[str]
    #: Each selected framework's answer, in the order of the selection.
    preconditions: Mapping[FrameworkName, PreconditionResult]
    #: Each framework whose precondition holds. A refused one has no entry.
    lanes: Mapping[FrameworkName, PreparedLanes]
    #: The output of the node, which ADK hands each lane agent as its user turn.
    #: It repeats :attr:`domain_packs` and :attr:`preconditions` from the same
    #: values, because the event carries them too.
    output: dict[str, Any]


def derive_preparation(
    inputs: PreparationInputs,
    options: Mapping[str, Mapping[str, object]],
    frameworks: Sequence[FrameworkName],
    domain_loader: MarkdownLoader,
    package_loaders: Mapping[FrameworkName, MarkdownLoader],
) -> Preparation:
    """Run each framework's precondition, then derive what its lane agents read.

    It returns one :class:`Preparation` and has no effect:
    :func:`~katra.graph.prepare_analysis` writes it, moves the deadline and
    routes. A framework whose precondition does not hold has its answer in the
    result, and no lanes.

    The caller checks first that ``options`` satisfies each selected framework
    (:func:`~katra.graph.prepare_analysis` refuses the rest). ``inputs`` holds
    the typed graph of the job and the model with the catalog projected in.
    The function reads no record of the job: it reads ``inputs`` and the typed
    graph only.

    Crossings are computed here rather than extracted, so no agent can be handed
    a crossing that contradicts the zones in the model it is reading. The same
    argument carries four more artifacts, all of them functions of the
    validated model and its catalog:

    * **The evidence catalog** (:mod:`katra.evidence`) — the closed
      set of facts an agent may cite, from the model *and* the settled rows.
      Agents are shown its **references only**:
      each spells out the fact it stands for, and the fields behind it are the
      element and flow IDs of the model rendered directly above, so sending the
      resolved objects too would restate what the agent is about to read.
      :func:`~katra.graph.preparation_inputs` derives it for this step, and
      the fan-in derives it again, so the set an agent chose from and the set
      its choice resolves against cannot differ.
    * **Candidates** (:mod:`katra.candidates`) — the structural
      conditions each lane's rules fire on, kept per ``(framework, lane)`` so
      an agent reads only its own. They are *leads*, and nothing downstream of
      the prompt reads them: a candidate cannot become a claim, cannot ground
      one, and does not appear in the report.
    * **Domain packs** (:mod:`katra.domains`) — the reference
      material this model earns. Selected here rather than composed into the
      instruction because the selection is per-job and the graph is built once.
    * **The stripped model** — see :func:`_without_source_fields`. Every critic
      templates against this same key, so it is stripped there too, and none of
      them reads a submitter's words except the ones a finding chose to quote.

    **What is shared and what is not.** The model, its crossings, the evidence
    catalog and the domain packs are the job's and are derived once for every
    framework — #162's ruling that one extraction serves them all is exactly what
    makes that legal, and deriving them twice would let two frameworks reason
    about two systems. Candidates and the retrieved corpus are the *package's*:
    they come from its own rules, so they are derived per framework and kept
    per lane.

    Candidate facts carry caller-authored attribute values, so they are fenced
    with :func:`~katra.sources.render_fenced` exactly as the model is — the bytes
    are a subset of what already rides in ``{system_model}`` and they get the same
    treatment. The pack text is repo-authored and needs none.

    Each selected framework's precondition runs once over the typed graph of the
    one model, through
    :func:`~katra.frameworks.run_precondition`. Nothing is derived for a refused
    framework, so its candidates, its retrieval and its lane prompts are never
    built.
    """
    graph = inputs.graph
    catalog = inputs.evidence
    record = inputs.record
    packs = select_domain_packs(graph)
    rendered = {
        STATE_SYSTEM_MODEL: render_model(inputs.valid_model),
        STATE_BOUNDARY_CROSSINGS: render_crossings(graph),
        STATE_EVIDENCE_CATALOG: render_catalog(catalog, graph),
        # Beside the model rather than instead of it: a lane agent reasons over the
        # whole model and *selects* out of this. Neutral by construction — the
        # roster enumerates the one shared model, so every framework's lanes read
        # the same table and a package registered tomorrow inherits it.
        STATE_ELEMENT_ROSTER: render_element_roster(graph),
        STATE_DOMAIN_SKILLS: compose_domain_skills(domain_loader, packs),
    }

    preconditions: dict[FrameworkName, PreconditionResult] = {}
    lanes: dict[FrameworkName, PreparedLanes] = {}
    for name in frameworks:
        nodes = FrameworkNodes(name)
        package = nodes.package
        preconditions[name] = run_precondition(package, graph)
        if preconditions[name] != "satisfied":
            continue
        lane_inputs = framework_lane_inputs(
            nodes, graph, options.get(name) or {}, package_loaders[name]
        )
        for lane in nodes.lanes:
            rendered |= lane.state(lane_inputs.artifacts[lane.lane])
        # The record of what this framework's agents were given, made here
        # because here is where it is chosen, and kept per framework
        # because a rule and a document both belong to the package that declared
        # them. Sorted and deduplicated: it is a set of rules that matched, and
        # firing order across independent lanes is not a fact about anything.
        retrieved = Retrieved(
            knowledge_docs=sorted(set(lane_inputs.retrieved)),
            fired_rules=sorted(
                {
                    candidate.rule_id
                    for candidate_set in lane_inputs.candidates.values()
                    for candidate in candidate_set.candidates
                }
            ),
            catalog_leads=(
                None
                if record is None
                else catalog_leads(
                    lane_inputs.candidates,
                    generate_candidates(
                        record.unprojected,
                        package.lanes,
                        package.rules,
                    ),
                )
            ),
        )
        lanes[name] = PreparedLanes(lane_inputs, retrieved)

    return Preparation(
        graph=graph,
        rendered=rendered,
        domain_packs=list(packs),
        preconditions=preconditions,
        lanes=lanes,
        output={
            "element_count": len(graph_element_nodes(graph)),
            "crossing_count": len(graph.crossings()),
            "evidence_count": len(catalog),
            "candidate_count": sum(
                len(found.candidates)
                for each in lanes.values()
                for found in each.inputs.candidates.values()
            ),
            "domain_packs": list(packs),
            "knowledge_doc_count": sum(
                len(each.retrieved["knowledge_docs"]) for each in lanes.values()
            ),
            "preconditions": preconditions,
            "assertion_count": None if record is None else record.counted,
            "assertions_refused": None if record is None else record.refused,
        },
    )
