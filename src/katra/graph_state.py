"""The state of the graph: its keys, the names they are built from, and its interface.

A node of :mod:`katra.graph` reads and writes the ADK session state through
:class:`SessionState`. This module declares each key, the type of its value and
its family, and it names the lanes and the nodes of each framework
(:class:`Lane`, :class:`FrameworkNodes`), because the same two classes derive
each per-lane and per-framework key. It imports nothing from :mod:`katra.graph`.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Generic, Literal, TypedDict, TypeVar, cast, get_args

from katra.claims import FrameworkName, quote_check_ran
from katra.frameworks import (
    FrameworkPackage,
    FrameworkSchemas,
    PreconditionResult,
    package_for,
    schemas_for,
)
from katra.model_tiers import FrameworkRole, lane_key, tier_key
from katra.prompts import CAPABILITY_TABLE_KEY
from katra.sections import PlanState
from katra.validation import RepairScope

#: What a node of one framework does. :meth:`FrameworkNodes.node` gives the
#: name of the node.
NodeRole = Literal[
    "join", "merge", "critic", "router", "recritic", "rereview", "critic_failed"
]

# The per-framework half. Each of these is a *role*, and a graph carries one
# node per role per selected framework, named ``<role>_<framework>``; the lane
# agents are named ``analyze_<framework>_<lane>``. :class:`Lane` and
# :class:`FrameworkNodes` build those names.
JOIN_ROLE = "join"
MERGE_ROLE = "merge"
# The critic and the re-ask each also run on a tier key of their own role.
CRITIC_ROLE: FrameworkRole = "critic"
ROUTER_ROLE = "router"
RECRITIC_ROLE: FrameworkRole = "recritic"
REREVIEW_ROLE = "rereview"
CRITIC_FAILED_ROLE = "critic_failed"

#: Every per-framework role, so :meth:`FrameworkNodes.node` names a set rather
#: than a count. A tuple is a fact ``tests/test_graph.py`` reads; a count in
#: prose is not.
ROLES: tuple[NodeRole, ...] = get_args(NodeRole)


SKIP_ROUTE = "skip"
"""The run-time precondition gate's refusal route, shared by every framework.

One route rather than one per framework, because every ``skip`` edge has the
same target: ``assemble``. See
:attr:`FrameworkNodes.skip_route`, which reads it, for the whole of the
argument."""

#: An artifact a lane agent is given, by the prompt placeholder it fills.
LaneArtifact = Literal["candidates", "scope", "reference_notes", "prior_cases"]


_T = TypeVar("_T")


class StateKey(str, Generic[_T]):
    """A structured state key, with the type of the value it holds.

    The key is its own text, so the session state stays a flat mapping of
    strings. The type exists for the type checker alone: :meth:`of` and
    :meth:`required` give it to a reader. :meth:`SessionState.put` holds a node
    to it, and :meth:`entry` holds a driver that seeds a run to it.
    """

    def of(self, state: SessionState | Mapping[str, Any]) -> _T | None:
        """The value of this key in ``state``, or ``None`` where no node wrote it.

        **The typed read of a structured key**, from a node's session and
        from the final state of a run.
        """
        return cast("_T | None", state.get(self))

    def required(self, state: Mapping[str, Any]) -> _T:
        """The value of this key in ``state``, or a ``KeyError`` where it is absent.

        For a reader of a seed or of a run's state that a missing key makes
        meaningless.
        """
        return cast("_T", state[self])

    def entry(self, value: _T) -> dict[str, Any]:
        """This key with ``value``, to merge into the state a run starts from.

        For a driver, which seeds a plain mapping before a session exists.
        """
        return {self: value}


class RepairBaseline(TypedDict):
    """What the first gate held, for the overlay of the repair."""

    model: dict[str, Any]
    scope: RepairScope
    implicated: list[str]
    shown: dict[str, int]
    refused: dict[str, list[dict[str, Any]]]


class Retrieved(TypedDict):
    """What ``prepare`` gave one framework's lanes, for its block to record."""

    knowledge_docs: list[str]
    fired_rules: list[str]
    catalog_leads: int | None


# The per-lane artifacts, as ``{placeholder}`` in ``analyze.md`` against the
# state-key prefix it resolves to. :meth:`Lane.key` builds each key from it, for
# the placeholder that :meth:`Lane.prompt_bindings` substitutes and for the
# entry that :meth:`Lane.state` writes.
#
# One key per artifact per ``(framework, lane)`` rather than one, for the reason
# ``{lane}`` is substituted at build time: the lane agents run in parallel
# against a single session state, which cannot hold N values for one key.
# Handing every agent every lane's material would also fill most of the block with
# other people's leads, and the material genuinely differs per lane — the candidate
# rules that selected the corpus documents fired per lane, and the rule counts
# behind the scope differ per category.
LANE_ARTIFACTS: Mapping[LaneArtifact, str] = MappingProxyType(
    {
        "candidates": "candidates",
        "scope": "scope",
        "reference_notes": "notes",
        "prior_cases": "cases",
    }
)


def _identifier(value: str) -> str:
    """One slug as a Python identifier, which a graph node name must be."""
    return value.replace("-", "_")


@dataclass(frozen=True)
class Lane:
    """One lane agent's lane: its graph node, its keys, its prompt bindings.

    The graph runs one of these per ``(framework, lane)`` pair, in parallel, and
    every per-lane name is derived here. That is the point: the write and the
    substitution come from one declaration, so the key function, the ``prepare``
    write and the instruction's replace chain cannot disagree.

    **The framework is part of every name.** Two packages may legitimately
    declare a lane of the same name, and a graph carrying both would otherwise
    build two nodes called ``analyze_spoofing`` and hand them one state key to
    fight over. That is also why the report's node names moved with
    ``schema_version`` 3.0: a consumer keying on ``analyze_spoofing`` in
    ``nodes[].node`` does not error, it matches nothing, silently.
    """

    framework: FrameworkName
    lane: str

    @property
    def slug(self) -> str:
        """This pair as an identifier, unique across every carried framework."""
        return f"{_identifier(self.framework)}_{_identifier(self.lane)}"

    @property
    def node_name(self) -> str:
        """This lane agent's graph node name (an identifier, unlike the ID)."""
        return f"analyze_{self.slug}"

    @property
    def drafts_key(self) -> StateKey[dict[str, Any]]:
        """Where this lane agent parks its proposals for its framework's merge."""
        return StateKey(f"drafts_{self.slug}")

    @property
    def strays_key(self) -> StateKey[list[dict[str, Any]]]:
        """Where this lane's batch calls park the proposals that code dropped,
        each for naming a target of another batch and none of its own, for
        its framework's merge."""
        return StateKey(f"strays_{self.slug}")

    def key(self, artifact: LaneArtifact) -> str:
        """Where ``prepare`` parks one of this lane's inputs."""
        return f"{LANE_ARTIFACTS[artifact]}_{self.slug}"

    @property
    def prompt_bindings(self) -> dict[str, str]:
        """What each ``{placeholder}`` in ``analyze.md`` becomes for this lane.

        ``{lane}`` becomes the lane slug itself. Every other placeholder becomes
        *the name of this lane's state key*, so what ADK templates at run time is
        ``{candidates_stride_spoofing}`` — one prompt file, one binding set per
        lane, no lane reading another's leads.
        """
        return {
            "lane": self.lane,
            **{name: f"{{{self.key(name)}}}" for name in LANE_ARTIFACTS},
        }

    def state(self, artifacts: Mapping[LaneArtifact, str]) -> dict[str, str]:
        """This lane's state entries, given one rendered value per artifact.

        Keyed by placeholder on the way in and by state key on the way out,
        which is the whole translation. Fails closed on a partial set: a
        missing artifact would leave the placeholder ADK templates pointing at
        a key nothing wrote, and that raises at the first LLM call rather than
        here.
        """
        if set(artifacts) != set(LANE_ARTIFACTS):
            missing = sorted(set(LANE_ARTIFACTS) - set(artifacts))
            extra = sorted(set(artifacts) - set(LANE_ARTIFACTS))
            raise ValueError(
                f"lane {self.framework}/{self.lane!r} state:"
                f" missing {missing}, unknown {extra}"
            )
        return {self.key(name): value for name, value in artifacts.items()}


@dataclass(frozen=True)
class FrameworkNodes:
    """One framework's whole half of the graph: its lanes and its six own nodes.

    Everything between ``prepare`` and ``assemble`` is per framework — a lane
    agent per lane, then that framework's own fan-in, critic, router, bounded
    re-ask, second look and failure node — because a critic rules its own
    framework's drafts against its own framework's question. Two frameworks'
    subgraphs never touch: they fan out from the one prepared model and fan back
    in at ``assemble``, which is the only node that sees both.

    A node name and the state key it writes are derived from the same
    ``name``, so a graph carrying two frameworks cannot cross their wires.
    """

    name: FrameworkName

    @property
    def package(self) -> FrameworkPackage:
        return package_for(self.name)

    @property
    def schemas(self) -> FrameworkSchemas:
        return schemas_for(self.name)

    @property
    def lanes(self) -> tuple[Lane, ...]:
        return tuple(Lane(self.name, lane) for lane in self.package.lanes)

    def node(self, role: str) -> str:
        """This framework's graph node name for one of :data:`ROLES`."""
        return f"{role}_{_identifier(self.name)}"

    def key(self, artifact: str) -> str:
        """This framework's own state key for one of its artifacts."""
        return f"{artifact}_{_identifier(self.name)}"

    def parked(self, artifact: StateKey[_T]) -> StateKey[_T]:
        """:meth:`key` for a structured artifact, with the type of its value."""
        return StateKey(self.key(artifact))

    @property
    def run_route(self) -> str:
        """The route ``prepare`` emits when this framework's precondition holds."""
        return f"run_{_identifier(self.name)}"

    @property
    def skip_route(self) -> str:
        """The route ``prepare`` emits when this framework's precondition refuses.

        **One shared route, unlike every other name on this class.** A ``run``
        route reaches this framework's own lane agents, so it has to carry the
        framework; every ``skip`` reaches ``assemble``, so a route per framework
        would declare N copies of one ``prepare -> assemble`` edge — which ADK's
        graph validation refuses outright, and which a build carrying two
        frameworks is the first thing to hit.

        Nothing is lost by sharing it. The route decides topology and nothing
        else: *which* framework was refused is parked under that framework's own
        ``precondition`` key, and ``assemble`` reads it there. A job refusing one
        of two emits ``["skip", "run_<other>"]``, and ADK fires every edge
        matching any value in that list, so exactly the two intended edges fire.
        """
        return SKIP_ROUTE

    @property
    def tier_nodes(self) -> dict[str, str]:
        """This framework's graph node names against the tier keys they run on.

        Each lane has its own key, ``analyze/<framework>/<lane>``. A node map
        that does not set it runs the lane on ``analyze/<framework>``.
        """
        return {
            **{lane.node_name: lane_key(self.name, lane.lane) for lane in self.lanes},
            self.node(CRITIC_ROLE): tier_key(CRITIC_ROLE, self.name),
            self.node(RECRITIC_ROLE): tier_key(RECRITIC_ROLE, self.name),
        }


# --- State keys -------------------------------------------------------------
#
# The keys the prompt files template against carry *rendered* text, since ADK
# substitutes ``str(value)`` into an instruction. The structured values the
# FunctionNodes pass between themselves live under their own keys.
#
# Two key families, and the invariant that keeps them honest:
# *structured* keys are the code's view (Pydantic round-trips), *rendered*
# keys are the model's view (:func:`~katra.sources.prompt_json` output). Both
# copies of an artifact are kept on purpose — reading back exactly the bytes a
# model saw is what makes a failed job debuggable — so the rule that stops them
# drifting is: **a rendered key is written once by the FunctionNode that derives it,
# and never read by Python.** No node mutates an artifact after rendering it.
#
# :class:`SessionState` is what holds that rule. Each key is declared into one
# family below, and a node writes through the method for its family; there is
# deliberately no way to read a rendered key back. A structured key is a
# :class:`StateKey`, which carries the type of its value; a rendered key is a
# plain string, because every rendered value is text.

STATE_INPUT_TEXT = "input_text"
# The job's sources as ``label -> text``, for the two checks that take data
# from outside the model: the gate rule that an element's citation names a
# source the job actually carried, and the fan-in's check that a
# finding's quote is really in the source it names. Written by the executor
# beside the rendered input, never by a node.
#
# The structured counterpart of :data:`STATE_INPUT_TEXT`, which holds the same
# bytes *rendered* — one key per view, under this module's rule that a rendered
# key is written once and never read back by Python.
STATE_SOURCE_TEXTS = StateKey[dict[str, str]]("source_texts")
# The Sources without the one that holds the submitter's answers, rendered for
# the capability reader of a **Linked Job**. Code drops each row that quotes an
# answer, so the reader gets none, as in each other job. The executor writes it
# beside :data:`STATE_INPUT_TEXT`, only for a job that seeds
# :data:`STATE_UNREAD_CAPABILITIES`.
STATE_SUBMITTED_TEXT = "submitted_text"
# Each ``diagram`` Source's reading as JSON, by label (ADR 0121): the structure
# rendered into :data:`STATE_INPUT_TEXT`, kept structured for the gate.
STATE_DIAGRAM_READINGS = StateKey[dict[str, dict[str, Any]]]("diagram_readings")
STATE_SYSTEM_MODEL = "system_model"
STATE_BOUNDARY_CROSSINGS = "boundary_crossings"
STATE_EVIDENCE_CATALOG = "evidence_catalog"
STATE_ELEMENT_ROSTER = "element_roster"
# The domain packs this job's model earned, already composed to text. One key
# for every lane of every framework, because the selection is a fact about the
# model rather than about a lane — or about a framework.
STATE_DOMAIN_SKILLS = "domain_skills"
STATE_PREVIOUS_MODEL = "previous_model"
STATE_VALIDATION_ISSUES = "validation_issues"
# The capability reader's table: each active capability that no statement answers
# yet, rendered by the validity gate for the reader that runs next. A job whose
# packages read no Capability has no reader and no table.
STATE_CAPABILITY_TABLE = CAPABILITY_TABLE_KEY
STATE_REPAIR_SCOPE = "repair_scope"
# The machine-readable half of what ``validate`` parks for ``repair``: the
# normalized model the issues cite and the scope a repair of them may change,
# read back by ``revalidate`` to put every uncited element back (#675 D01).
STATE_REPAIR_BASELINE = StateKey[RepairBaseline]("repair_baseline")
# What the repair pass was allowed to change and what it changed anyway,
# written by ``revalidate`` and carried onto the report by ``assemble``.
STATE_MODEL_REPAIR = StateKey[dict[str, Any]]("model_repair")
# Each stated control that no word of its cited source echoes
# (:func:`~katra.basis.unbased_controls`), written by ``validate`` over the
# model extraction wrote, and carried onto the report by ``assemble``.
STATE_UNBASED_CONTROLS = StateKey[list[dict[str, Any]]]("unbased_controls")
# Each stated ``technology`` or ``protocol`` that no word of its cited source
# echoes and no Assumption covers (:func:`~katra.basis.read_attributes`),
# written by ``validate`` beside :data:`STATE_UNBASED_CONTROLS`.
STATE_UNBASED_ATTRIBUTES = StateKey[list[dict[str, Any]]]("unbased_attributes")

STATE_EXTRACTED_MODEL = StateKey[dict[str, Any]]("extracted_model")
#: The plan of the calls of ``extract`` for a job that does not take one call
#: (:func:`~katra.sections.extract_plan`), written by
#: :func:`~katra.execution.seed_state`: the labels of the diagrams that code
#: models, and what each text call reads. ``None`` for a job of one call.
STATE_EXTRACT_PLAN = StateKey[PlanState | None]("extract_plan")
#: The model that code merged from the calls of ``extract`` on a job of
#: several units (:mod:`katra.merge`), with each element's citations. The
#: emission of the node holds the first citation of each element, because
#: the schema of a model's answer holds one, so the first gate reads this key.
STATE_MERGED_MODEL = StateKey[dict[str, Any]]("merged_model")
#: The element IDs of the merged model that each unit of a merge names, its
#: members and its resolved stubs, one list for each call of ``assert``
#: (:func:`~katra.sections.assert_section_calls`). Each section call reads
#: those elements (:func:`~katra.graph.assert_callback`).
STATE_SECTION_ELEMENTS = StateKey[list[list[str]]]("section_elements")
#: Each section call of ``assert`` on a job in sections, as an
#: :class:`~katra.assertions.AssertCall`, in the order of the rows of the
#: joined proposal (:func:`~katra.graph.assert_callback`). ``prepare`` reads it.
STATE_ASSERT_SECTIONS = StateKey[list[dict[str, Any]]]("assert_sections")
# What ``extract`` emitted, kept apart from the key it arrived in. ``repair``
# writes its own emission over :data:`STATE_EXTRACTED_MODEL`, so after a
# repair nothing else holds the first pass, and a driver that archives a run
# reads it here whichever route the gate took (#961).
STATE_FIRST_PASS = StateKey[dict[str, Any]]("first_pass")
# What ``assert`` emits: a ``CatalogProposal``, before code resolves its rows
# into a catalog. Structured, because a driver reads it back and resolves it —
# see :meth:`~katra.assertions.AssertionRecord.of`.
STATE_ASSERTION_PROPOSAL = StateKey[dict[str, Any]]("assertion_proposal")
# What ``capabilities`` emits: a ``CapabilityReading``, before code checks its
# rows and writes them into the valid model (ADR 0086).
STATE_CAPABILITY_READING = StateKey[dict[str, Any]]("capability_reading")
#: Each key that the run of a Linked Job asks the capability reader for
#: (:attr:`~katra.jobs.Resumption.unread`). The node ``unread_capabilities``
#: renders the table of the reader from it, and ``stated`` drops a row on any
#: other key. Absent on each other job.
STATE_UNREAD_CAPABILITIES = StateKey[list[str]]("unread_capabilities")
# What ``prepare`` made of that proposal: an ``AssertionRecord``, the catalog
# every lane selected from and the rows the resolver refused. Written once by
# ``prepare`` and read by every ``merge`` and by ``assemble``, so the catalog an
# agent chose from, the one its choice resolves against and the one the report
# embeds are one value resolved once. Absent on a graph that runs no pass.
STATE_ASSERTION_CATALOG = StateKey[dict[str, Any]]("assertion_catalog")
STATE_VALID_MODEL = StateKey[dict[str, Any]]("valid_model")
# What ``prepare`` put in front of every lane of every framework: the packs this
# model earned. Written where the selection happens rather than recomputed at a
# fan-in, because a second derivation could disagree with the one the agents
# actually read — the same reason the evidence catalog is derived once and
# resolved against itself. Neutral, because #162 ruled one extraction and one
# pack selection serve every framework.
STATE_DOMAIN_PACKS = StateKey[list[str]]("domain_packs")
STATE_ANALYSIS = StateKey[dict[str, Any]]("analysis")
STATE_REJECTION = StateKey[str]("rejection")
# What each selected framework was asked for, as ``name -> options``, exactly as
# the input ladder validated it against that package's own ``options`` model.
#
# **Job data, not graph shape.** Two jobs selecting the same frameworks with
# different options share one built graph, so the values arrive per run and the
# driver seeds them. A framework whose options select which requirements apply
# produces a different answer under different ones, which is why they reach the
# lane agents and the block rather than only the report's ``job`` field.
STATE_FRAMEWORK_OPTIONS = StateKey[dict[str, dict[str, Any]]]("framework_options")
# The submitter's answers to an earlier report's link questions, as the job
# record holds them. Job data like the options, seeded per run by the driver;
# ``prepare`` writes each as a stated ``represented-by`` row before the gate.
STATE_LINK_ANSWERS = StateKey[list[dict[str, Any]]]("link_answers")
# The submitter's answers to a report's open facts, seeded the same way. An
# attribute answer is already written onto the seeded model; ``prepare``
# writes the assertion answers at the places of the rows they answer, and a
# row for each attribute answer of a pair of ``EQUIVALENT_FACTS``.
STATE_FACT_ANSWERS = StateKey[list[dict[str, Any]]]("fact_answers")
# Each fact a Control writes, with the Control's name (ADR 0125), seeded the
# same way. Each is one line of the answers Source, which ``prepare`` composes
# again so that each quote reads that text.
STATE_CONTROL_LINES = StateKey[list[list[Any]]]("control_lines")
# Each Control that applies to the job, with its resolved scope and its
# ticked rows, seeded the same way. The fan-in keeps each unit a row names,
# and ``assemble`` moves each finding a row covers to the mitigated claims
# (ADR 0172).
STATE_APPLIED_CONTROLS = StateKey[list[dict[str, Any]]]("applied_controls")

#: The job-wide state keys ``analyze.md`` templates, which every lane of every
#: framework reads as one value. With :data:`LANE_ARTIFACTS` and ``{lane}`` they
#: are every placeholder the prompt declares, which ``tests/test_graph.py``
#: holds, so :meth:`~katra.execution.GraphRun.lane_material` keeps
#: the whole of what a lane read and a key the prompt gains cannot go unkept.
LANE_SHARED_KEYS: tuple[str, ...] = (
    STATE_INPUT_TEXT,
    STATE_SYSTEM_MODEL,
    STATE_BOUNDARY_CROSSINGS,
    STATE_EVIDENCE_CATALOG,
    STATE_ELEMENT_ROSTER,
    STATE_DOMAIN_SKILLS,
)

# The per-framework keys, as artifact names. Each is spelled
# ``<artifact>_<framework>`` by :meth:`FrameworkNodes.key`, so two frameworks'
# fan-ins never write one key.
#
# ``drafts`` holds one framework's merged drafts whole, because that is what
# the :class:`~katra.critic_round.CriticRound` merges rulings onto;
# ``draft_view`` is the *prompt* view of the same drafts, built by the round
# and narrowed to the fields a verdict is reached from. ``merge`` writes it
# over the whole round, and each critic call reads its own batch's view in its
# place (:func:`~katra.graph.critic_callback`); the re-ask keys work the same way for
# each batch the re-ask calls (:func:`~katra.graph.recritic_callback`). ``marks`` is
# every service-owned mark that fan-in produced, as one
# :class:`~katra.claims.AnalysisMarks` — one key rather than one per mark
# kind, since they share an owner, a standing and a policy.
FRAMEWORK_RENDERED_ARTIFACTS: tuple[str, ...] = (
    "draft_view",
    "previous_review",
    "critic_issues",
    "draft_roster",
    "unreconciled_drafts",
)
# ``precondition`` holds what this framework's own gate answered about the
# shared model, as one of the three :data:`~katra.frameworks.
# PreconditionResult` states. Written by ``prepare`` for every selected
# framework and read by ``assemble``, so the block a refused framework produces
# states the reason its lanes did not run.
#
# Each constant is an artifact name with the type of its value, and
# :meth:`FrameworkNodes.parked` makes one framework's key from it.
PARKED_DRAFTS = StateKey[list[dict[str, Any]]]("drafts")
PARKED_COVERAGE = StateKey[list[dict[str, Any]]]("coverage")
# Unit -> why this job could not settle it. Written by the fan-in, read by
# ``assemble``, and empty for a package that defers nothing.
PARKED_DEFERRED = StateKey[dict[str, str]]("deferred")
# Unit -> the kind a Control row kept it from ``deferred`` for. Written by
# the fan-in, read by ``assemble``, which returns a unit whose kept draft
# no row covers.
PARKED_UNDEFERRED = StateKey[dict[str, str]]("undeferred")
# Unit -> why the package's own rules ruled it out of this model, before
# any lane ran. Written by ``prepare``, read by ``assemble``, and empty
# for a package whose rules rule nothing out.
PARKED_RULED_OUT = StateKey[Mapping[str, str]]("ruled_out")
# Unit -> why the package's own rules say it applies to this model.
# Written by ``prepare``, read by the fan-in, which refuses a draft that
# rules such a unit out; empty for a package with no applicability rule.
PARKED_RULED_IN = StateKey[Mapping[str, str]]("ruled_in")
# The lanes whose closed unit set has nothing left once the package's rules
# rule units out. Written by ``prepare``, read by each lane agent's model
# callback, which answers an empty batch instead of calling the model.
PARKED_IDLE_LANES = StateKey[list[str]]("idle_lanes")
# Each lane's candidates, as ``prepare`` rendered them into the lane's
# instruction. Written by ``prepare``, read by the model callback of a lane
# in target batches, which gives each call its own part of them.
PARKED_CANDIDATE_SETS = StateKey[dict[str, dict[str, Any]]]("candidate_sets")
PARKED_MARKS = StateKey[dict[str, Any]]("marks")
# Whether this framework's fan-in ran the quote check
# (:attr:`~katra.fan_in.FanIn.quotes_checked`). Written by the
# fan-in, read by the critic round and by ``assemble``.
PARKED_QUOTES_CHECKED = StateKey[bool]("quotes_checked")
PARKED_PRECONDITION = StateKey[PreconditionResult]("precondition")
PARKED_RETRIEVED = StateKey[Retrieved]("retrieved")
PARKED_REVIEWED = StateKey[dict[str, Any]]("reviewed")
PARKED_ACCEPTED = StateKey[bool]("accepted")
# The first critic pass's rulings, as returned, and the drafted IDs its
# problems named. Written by the first ``route_review`` on its ``revise``
# edge, read by the second, which merges the re-ask onto them.
PARKED_FIRST_REVIEW = StateKey[list[dict[str, Any]]]("first_review")
PARKED_REPAIRABLE = StateKey[list[str]]("repairable")

#: Every structured artifact that each framework parks.
FRAMEWORK_STRUCTURED_ARTIFACTS: tuple[StateKey[Any], ...] = (
    PARKED_DRAFTS,
    PARKED_COVERAGE,
    PARKED_DEFERRED,
    PARKED_UNDEFERRED,
    PARKED_RULED_OUT,
    PARKED_RULED_IN,
    PARKED_IDLE_LANES,
    PARKED_CANDIDATE_SETS,
    PARKED_MARKS,
    PARKED_QUOTES_CHECKED,
    PARKED_PRECONDITION,
    PARKED_RETRIEVED,
    PARKED_REVIEWED,
    PARKED_ACCEPTED,
    PARKED_FIRST_REVIEW,
    PARKED_REPAIRABLE,
)

#: Keys holding bytes a model reads and Python does not. Written once by the
#: node that derives them, then templated into an instruction by ADK.
SHARED_RENDERED_KEYS: frozenset[str] = frozenset(
    {
        STATE_INPUT_TEXT,
        STATE_SUBMITTED_TEXT,
        STATE_SYSTEM_MODEL,
        STATE_BOUNDARY_CROSSINGS,
        STATE_EVIDENCE_CATALOG,
        STATE_ELEMENT_ROSTER,
        STATE_DOMAIN_SKILLS,
        STATE_PREVIOUS_MODEL,
        STATE_VALIDATION_ISSUES,
        STATE_REPAIR_SCOPE,
        STATE_CAPABILITY_TABLE,
    }
)

#: Keys holding values a later node or a driver reads back. Every one of them
#: round-trips through a Pydantic model or a plain mapping.
SHARED_STRUCTURED_KEYS: frozenset[StateKey[Any]] = frozenset(
    {
        STATE_SOURCE_TEXTS,
        STATE_DIAGRAM_READINGS,
        STATE_EXTRACTED_MODEL,
        STATE_FIRST_PASS,
        STATE_EXTRACT_PLAN,
        STATE_MERGED_MODEL,
        STATE_SECTION_ELEMENTS,
        STATE_ASSERT_SECTIONS,
        STATE_ASSERTION_PROPOSAL,
        STATE_CAPABILITY_READING,
        STATE_UNREAD_CAPABILITIES,
        STATE_ASSERTION_CATALOG,
        STATE_VALID_MODEL,
        STATE_DOMAIN_PACKS,
        STATE_ANALYSIS,
        STATE_REJECTION,
        STATE_FRAMEWORK_OPTIONS,
        STATE_LINK_ANSWERS,
        STATE_FACT_ANSWERS,
        STATE_CONTROL_LINES,
        STATE_APPLIED_CONTROLS,
        STATE_REPAIR_BASELINE,
        STATE_MODEL_REPAIR,
        STATE_UNBASED_CONTROLS,
        STATE_UNBASED_ATTRIBUTES,
    }
)


@dataclass(frozen=True)
class GraphKeys:
    """Both key families for one graph, given the frameworks it carries.

    Derived rather than declared as two module constants, because which keys
    exist is a function of the selection: a graph built for one framework
    must not accept a write to another's key, and one built for two must accept
    both. Every node function takes this and opens its :class:`SessionState`
    through it, so the check a node passes is the check for the graph it is
    actually running in.
    """

    rendered: frozenset[str]
    structured: frozenset[str]

    @classmethod
    def of(cls, frameworks: Sequence[FrameworkName]) -> GraphKeys:
        nodes = [FrameworkNodes(name) for name in frameworks]
        return cls(
            rendered=frozenset(
                {
                    *SHARED_RENDERED_KEYS,
                    *(
                        node.key(artifact)
                        for node in nodes
                        for artifact in FRAMEWORK_RENDERED_ARTIFACTS
                    ),
                    *(
                        lane.key(artifact)
                        for node in nodes
                        for lane in node.lanes
                        for artifact in LANE_ARTIFACTS
                    ),
                }
            ),
            structured=frozenset(
                {
                    *SHARED_STRUCTURED_KEYS,
                    *(
                        node.key(artifact)
                        for node in nodes
                        for artifact in FRAMEWORK_STRUCTURED_ARTIFACTS
                    ),
                    *(lane.drafts_key for node in nodes for lane in node.lanes),
                    *(lane.strays_key for node in nodes for lane in node.lanes),
                }
            ),
        )

    def state(self, ctx) -> SessionState:
        """This graph's view of one node's session state."""
        return SessionState(ctx, self.rendered, self.structured)


class UndeclaredStateKey(KeyError):
    """A node wrote or read a key no family declares.

    Undeclared keys are how a rendered artifact and its structured counterpart
    come to disagree, and how a typo becomes a ``KeyError`` at the first LLM
    call instead of at the node that made it.
    """


class SessionState:
    """The one way a node touches the session, with the two families kept apart.

    ADK hands a FunctionNode a context whose ``state`` is a plain dict, and
    binds the next node's parameters out of it by name. That leaves the two
    key families indistinguishable at every call site, and the rule that keeps
    a rendered artifact and its structured counterpart from drifting — *a
    rendered key is written once and never read by Python* — was a comment.

    Here it is the interface. :meth:`prompt` writes a rendered key and
    :meth:`put` writes a structured one; each rejects a key from the other
    family, and there is **no method that reads a rendered key at all**. The
    rule holds because the operation does not exist, not because a reviewer
    remembered it.

    A structured key carries the type of its value (:class:`StateKey`), so the
    type checker refuses a :meth:`put` of another type, and :meth:`StateKey.of`
    reads the value back with that type.

    Both methods also reject a key neither family declares, so a mistyped key
    fails at the node that wrote it rather than at the model call that would
    have templated it.

    The two families are handed in rather than read from module constants: a
    graph's keys are a function of the frameworks it was built for
    (:meth:`GraphKeys.of`), so a node checks against the graph it is running in.
    """

    def __init__(
        self, ctx, rendered: Collection[str], structured: Collection[str]
    ) -> None:
        self._state = ctx.state
        self._rendered = rendered
        self._structured = structured

    def prompt(self, key: str, text: str) -> None:
        """Write a rendered key: bytes for a model, never read back here."""
        if key not in self._rendered:
            raise UndeclaredStateKey(f"{key!r} is not a rendered state key")
        self._state[key] = text

    def put(self, key: StateKey[_T], value: _T) -> None:
        """Write a structured key: a value a later node or a driver reads."""
        if key not in self._structured:
            raise UndeclaredStateKey(f"{key!r} is not a structured state key")
        self._state[key] = value

    def get(self, key: StateKey[Any]) -> object:
        """Read a structured key, or ``None`` where the node that writes it did not.

        :meth:`StateKey.of` calls it and gives the value its type, so a node
        reads through the key.

        ``None`` is load-bearing rather than a convenience: an LLM node that
        emits no text writes no key, and telling that absence from a written
        empty value is what :class:`~katra.graph.SilentNodeError` is for.
        """
        if key not in self._structured:
            raise UndeclaredStateKey(f"{key!r} is not a structured state key")
        return self._state.get(key)


class MissingSourceTexts(KeyError):
    """The session state holds no :data:`STATE_SOURCE_TEXTS`.

    :func:`~katra.execution.seed_state` writes the key for every
    job, so its absence is a defect in whatever built the state. An empty map
    is a different value: it states a job with no source texts.
    """


def seeded_source_texts(source_texts: Mapping[str, str] | None) -> dict[str, str]:
    """The job's map of source texts, or :class:`MissingSourceTexts`.

    The one reader of the key's absence. A missing key read as an empty map
    skips every check against the sources with no sign.
    """
    if source_texts is None:
        raise MissingSourceTexts(
            f"the session state holds no {STATE_SOURCE_TEXTS!r}, which seed_state"
            " writes for every job"
        )
    return dict(source_texts)


def parked_quotes_checked(
    state: SessionState | Mapping[str, Any], nodes: FrameworkNodes
) -> bool:
    """Whether this framework's fan-in ran the quote check, from parked state.

    The one reader of the parked key, for a live session and for a failure
    dump. ``merge`` writes the key beside the drafts, so its shapes are:

    * ``True`` or ``False``: the fan-in's own value.
    * Absent: no fan-in ran (a framework its precondition refused), or a
      failure dump holds drafts and no key. No value says that a check ran,
      so it reads as unchecked, as :func:`~katra.claims.quote_check_ran`
      reads ``None``.
    """
    return quote_check_ran(nodes.parked(PARKED_QUOTES_CHECKED).of(state))
