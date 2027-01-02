"""The finding kind ``requirement``: a requirement of a catalog that applies.

A claim of this kind never reports a pass. A check of a published requirement needs
documentation, source code, configuration and the development team. A job here carries
prose about a system, so the input cannot show a pass. The three neutral **Verdict**
states carry the question that the kind can answer:

``confirmed``
    the requirement applies to this system, and the input does not show it
    satisfied.
``needs-info``
    the requirement applies, and the input does not settle it.
``rejected``
    the critic rules that the requirement does not apply.

``disclaimer.md`` of the framework says so to the reader of each report.

The record grades nothing: no severity, no confidence and no mitigations. So the folder
carries no ``severity_rubric.md``, because the gate refuses a rubric beside a record
that grades nothing. ``affected_element_ids`` stays empty on the many claims that
address a coding practice.

The layering is ``Claim``, then :class:`DraftRequirementRuling`, then
:class:`RequirementRuling`.

**The folder of a framework gives its catalog** (:class:`~katra.frameworks.folder.Catalog`):
the chapters, which are the lanes, the requirements with their levels, the rule that
says whether each one applies, and its question line. :func:`requirement_framework`
makes the types of one framework, and each of them holds the catalog of its own folder.
The three levels, the claim ID, the directions and each check belong to the kind.

An applicability row answers "is there a subject", never "is it met". A password rule
applies because users sign in with a password, and its minimum length is the conformance
question that a lane asks later. A subject that a system can lack is a capability, also
where a description rarely says so, because an unknown is a true answer.
"""  # noqa: W505

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from functools import cache, partial
from typing import Annotated, Any, ClassVar, Literal, cast, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    computed_field,
    create_model,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from katra.bands import Band, band_of
from katra.capabilities import (
    CAPABILITIES,
    CapabilityFact,
    CapabilityNeed,
    Decision,
    open_capability_needs,
)
from katra.claims import (
    CONDITIONAL_GROUNDS,
    REASON_MAX_CHARS,
    RULED_IN_UNRAISED_REASON,
    ApplicabilityEntry,
    BlockSummary,
    Claim,
    DecidingFact,
    FrameworkAnalysis,
    Ground,
    Proposal,
    ProposalBatch,
    RuledClaim,
    Ruling,
    RulingBatch,
    ScopeEntry,
    ScopeRefusal,
    ScopeState,
    build_block_summary,
    deferral_reason,
)
from katra.frameworks import FrameworkPackage, FrameworkPackageError, FrameworkSchemas
from katra.frameworks.folder import (
    Catalog,
    Folder,
    RequirementLevel,
    built,
    packaged,
)
from katra.graph_api import SystemGraph
from katra.model_size import clipped
from katra.parsing import table_entry
from katra.sources import EvidenceClass

__all__ = [
    "LEVELS",
    "DraftRequirementRuling",
    "RequirementAnalysis",
    "RequirementProposal",
    "RequirementProposals",
    "RequirementRuling",
    "RequirementRulings",
    "requirement_framework",
]

#: The levels, from the first layer of defence. They are cumulative: a run at level 2
#: rules on the requirements of level 1 and level 2.
LEVELS: tuple[RequirementLevel, ...] = get_args(RequirementLevel)

#: The bands, the highest first: level 1 down to level 3, then a claim that names no
#: published requirement.
BANDS: tuple[str, ...] = (*(f"level {level}" for level in LEVELS), "")

#: What a lane agent supplies as its ID key: the ``<section>.<requirement>`` pair
#: inside a chapter. The chapter is the graph's fact and the agent never spells
#: it, exactly as a STRIDE agent never spells its category.
REQUIREMENT_KEY_PATTERN = r"^\d{1,2}\.\d{1,2}$"

#: What a draft says of its requirement (ADR 0028).
DraftDirection = Literal["gap", "question", "excluded"]

#: The kind of evidence that would settle a ``question``, or ``""`` for a
#: ``gap`` or an ``excluded``.
NeededEvidence = Literal["", "prose", EvidenceClass]

#: The one field a lane writes for both: the direction, and for a question
#: the kind, joined by a hyphen. ``tests/test_asvs.py`` holds it to
#: :data:`DraftDirection` and :data:`NeededEvidence`.
DirectionAndKind = Literal[
    "gap",
    "excluded",
    "question-prose",
    "question-code",
    "question-config",
    "question-people",
]


class RequirementOptions(BaseModel):
    """The job-level values this kind needs: the level, and nothing else.

    **No default, and the package gate checks that.** A standard with levels tells the
    organization to choose one, so nothing in a **Valid System Model** picks it. A job
    that omits the level rejects on the input ladder, which is what stops one install
    inventing a level another install would not.

    ``extra="forbid"`` means an option a caller invented is refused there too,
    rather than ignored.
    """

    model_config = ConfigDict(extra="forbid")

    level: RequirementLevel


class DraftRequirementRuling(Claim):
    """One draft ASVS ruling: a claim plus the chapter it was reached in.

    Everything a lane agent's proposal establishes and nothing the critic rules
    on. The chapter and the direction are the two fields this framework adds.
    The graph stamps the chapter from the lane it is resolving rather than from
    anything an agent said, and the service copies the direction from the
    proposal.

    **Built by the service, never emitted by an agent**, on the same route
    STRIDE's drafts take: an agent answers in :class:`RequirementProposal`, and
    :func:`~katra.evidence.resolve_proposals` constructs this from that
    answer.
    """

    model_config = ConfigDict(extra="forbid")

    #: The catalog of the framework, in the class of each one.
    catalog: ClassVar[Catalog]

    #: The lane, as a closed set in the class of each framework.
    chapter: str
    # The lane's own statement of what the draft is (ADR 0028), carried from
    # the proposal so the critic reads it beside the grounds: an ``excluded``
    # on a verified absent element is the framework's exclusion, and a critic
    # that cannot see the direction rejected 96 of 99 of them as inferences.
    # Empty only on a claim read back from a report with no such field,
    # as ``rejected_because`` is: the service fills it from the
    # proposal, whose schema requires it, and recording nothing is truthful
    # where inventing a direction the lane never stated is not.
    direction: Literal["", DraftDirection] = ""
    # The claim side of the pair narrowed on the proposal above, and it has to
    # move with it: a proposal that validates must resolve into a claim that
    # validates, which is the rule `Proposal.verb`'s own comment states.
    verb: SkipJsonSchema[None] = None

    @classmethod
    def applicability(
        cls, graph: SystemGraph, options: Mapping[str, Any]
    ) -> list[ApplicabilityEntry]:
        """Whether each requirement at the job's level applies, and why.

        **The one reader of a requirement's decision.** Each requirement's rule
        in ``applicability.json`` is read over the
        capability facts of the typed graph
        (:meth:`~katra.graph_api.SystemGraph.capability_facts`).
        :meth:`ruled_out` reads these entries, so the lanes, the scope and the
        report hold one answer.
        """
        level = RequirementOptions.model_validate(options).level
        decisions = cls.catalog.applicability_for(level, graph.capability_facts())
        return [
            _entry(unit, decision, cls.catalog) for unit, decision in decisions.items()
        ]

    @classmethod
    def capability_keys(cls) -> frozenset[str]:
        """Every capability a row of the applicability table reads."""
        return cls.catalog.capability_keys

    @classmethod
    def unit_band(cls, unit: str) -> Band:
        """The band of a requirement: level 1 is the highest.

        The kind grades no harm, and a level is the priority of a requirement. An ID
        that the catalog does not hold ranks last. This is the one reader of how a
        requirement ranks, for a claim and for a capability question alike.
        """
        found = cls.catalog.by_id.get(unit)
        return band_of(BANDS, f"level {found.level}" if found else "")

    @classmethod
    def ruled_out(
        cls, graph: SystemGraph, options: Mapping[str, Any], lane: str
    ) -> dict[str, str]:
        """The chapter's requirements whose subject the input states is absent.

        Only a stated absence rules a requirement out: a capability the input
        does not mention is unknown, and the lane still rules on the
        requirement.
        """
        level = RequirementOptions.model_validate(options).level
        chapter = {
            requirement.id for requirement in cls.catalog.requirements_for(level, lane)
        }
        return {
            entry.unit: entry.reason
            for entry in cls.applicability(graph, options)
            if entry.unit in chapter and entry.state == "not-applicable"
        }

    @classmethod
    def ruled_in(
        cls, graph: SystemGraph, options: Mapping[str, Any], lane: str
    ) -> dict[str, str]:
        """The chapter's requirements the rule says apply, read off
        :meth:`applicability`."""
        level = RequirementOptions.model_validate(options).level
        chapter = {
            requirement.id for requirement in cls.catalog.requirements_for(level, lane)
        }
        return {
            entry.unit: entry.reason
            for entry in cls.applicability(graph, options)
            if entry.unit in chapter and entry.state == "applicable"
        }

    @classmethod
    def excludes(cls, draft: Claim) -> bool:
        """A draft whose lane stated ``excluded`` rules its requirement out."""
        return getattr(draft, "direction", "") == "excluded"

    @classmethod
    def open_capabilities(
        cls, graph: SystemGraph, options: Mapping[str, Any]
    ) -> dict[str, CapabilityNeed]:
        """How many requirements at the job's level each unknown capability could
        settle, and the band of the most important: level 1 highest.

        A requirement is counted once for each capability its decision misses,
        and once for each ancestor of one: an absent parent settles every
        requirement that reads a child, so the parent's count includes them.
        """
        level = RequirementOptions.model_validate(options).level
        known = graph.capability_facts()
        decisions = cls.catalog.applicability_for(level, known)
        return open_capability_needs(
            decisions, lambda unit: cls.unit_band(unit).order, known
        )

    @classmethod
    def units_for(cls, options: Mapping[str, Any], lane: str) -> tuple[str, ...]:
        """The chapter's requirement identifiers at the level the job asked for."""
        level = RequirementOptions.model_validate(options).level
        return tuple(
            requirement.id for requirement in cls.catalog.requirements_for(level, lane)
        )

    @classmethod
    def unit_of(cls, draft: Claim) -> str:
        """The requirement a draft rules on, which is this framework's unit."""
        return cls.catalog.requirement_of(draft.id)

    @classmethod
    def unsupported(cls, proposal: Any) -> str:
        """Why a proposal cannot become a draft, or ``""`` when it can.

        **Silence never confirms** (ADR 0028). A ``gap`` is the one direction
        the critic may confirm, and a confirmation needs a stated fact: a quote,
        or a catalogued attribute the model carries. A gap that rests on
        ``absent_elements`` alone argues from what the description does not
        say, which is the draft the critic rejected 93 times of 94 per case 01
        run. Dropped here, with the reason, so the report says what happened
        and the critic never reads it. A ``question`` on absence is a question,
        and an ``excluded`` on absence is what ADR 0027 allows.
        """
        if (
            proposal.direction == "gap"
            and not proposal.evidence_refs
            and not proposal.quotes
        ):
            return (
                "asserts a gap and rests on absent elements alone; a gap needs a"
                " stated fact, and what the description does not say is a question"
            )
        return ""

    @classmethod
    def text_of_unit(cls, unit: str) -> str:
        """The catalog's words for one unit, or ``""`` for an unknown ID."""
        return cls.catalog.published_text(unit)

    @classmethod
    def partition_proposals(
        cls,
        proposals: Sequence[Any],
        lane: str,
        carried: Collection[str],
        covered: Collection[str],
        catalog: Mapping[str, Ground],
    ) -> tuple[list[Any], dict[str, str]]:
        """Every requirement whose kind, as code reads it, this job cannot settle.

        The agent names the kind of evidence that would settle the requirement;
        this drops the ones that kind is not among what the job carries. A
        ``prose`` answer is kept, because a job carrying prose *can* settle it —
        the description was simply thin, and that is a request the submitter can
        act on rather than a wall.

        The reason names the kind, so the **Scope Entry** tells a reader what
        would answer the requirement instead of only that nothing did.

        A requirement in ``covered`` is kept whatever kind it names: a row of
        an applied Control names it, so a finding on it can reach the
        coverage rule (ADR 0172).

        Code reads the kind as ``prose`` where it can tell (#2364): a
        documentation requirement asks for a document, and a question that
        cites an open fact asks for a value the description could state. So the
        lane's ``code``, ``config`` or ``people`` there defers nothing.
        """
        kinds = {
            id(proposal): cls._kind_to_settle(proposal, lane, catalog)
            for proposal in proposals
        }
        defer = [
            proposal
            for proposal in proposals
            if kinds[id(proposal)]
            and kinds[id(proposal)] not in carried
            and cls.catalog.requirement_id(lane, proposal.requirement) not in covered
        ]
        kept = [proposal for proposal in proposals if proposal not in defer]
        return kept, {
            cls.catalog.requirement_id(lane, proposal.requirement): kinds[id(proposal)]
            for proposal in defer
        }

    @classmethod
    def _kind_to_settle(
        cls, proposal: RequirementProposal, lane: str, catalog: Mapping[str, Ground]
    ) -> NeededEvidence:
        """The kind of evidence that would settle ``proposal``, as code reads it.

        ``prose`` for a question on a documentation requirement, or one that cites
        an open fact (:data:`~katra.claims.CONDITIONAL_GROUNDS`); the lane's own
        kind otherwise.
        """
        kind = proposal.needs_evidence
        if kind in ("", "prose"):
            return kind
        if (
            cls.catalog.requirement_id(lane, proposal.requirement)
            in cls.catalog.documents
        ):
            return "prose"
        cited = (catalog.get(ref) for ref in proposal.evidence_refs)
        if any(ground.kind in CONDITIONAL_GROUNDS for ground in cited if ground):
            return "prose"
        return kind


#: How much of one quote a reason carries. A reason names each deciding fact's
#: first quote only, so it stays inside the entry's bound.
_QUOTE_CHARS = 200


def _deciding(fact: CapabilityFact) -> DecidingFact:
    return DecidingFact(
        capability=fact.key,
        state="present" if fact.state == "present" else "absent",
        derived_from=fact.derived_from,
        quotes=[clipped(quote, _QUOTE_CHARS) for quote in fact.evidence[:8]],
    )


def _stated(fact: CapabilityFact) -> str:
    quote = "".join(f" ({clipped(quote, _QUOTE_CHARS)})" for quote in fact.evidence[:1])
    return f"{fact.derived_from or fact.key} is {fact.state}{quote}"


def _entry(unit: str, decision: Decision, catalog: Catalog) -> ApplicabilityEntry:
    """One requirement's decision as the entry a report carries."""
    why = catalog.rows[unit].rationale
    if decision.state == "unknown":
        asked = "; ".join(
            table_entry(CAPABILITIES, key).page_question for key in decision.missing
        )
        return ApplicabilityEntry(
            unit=unit,
            state="unknown",
            missing=list(decision.missing),
            reason=clipped(
                f"Unknown: {why}, and the input does not say. {asked}",
                REASON_MAX_CHARS,
            ),
        )
    stated = "; ".join(_stated(fact) for fact in decision.deciding)
    if decision.state == "not-applicable":
        reason = f"Not applicable: {why}, and the input states {stated}."
    elif decision.deciding:
        reason = f"Applies: {why}, and the input states {stated}."
    else:
        reason = f"Applies to {catalog.subject}: {why}."
    return ApplicabilityEntry(
        unit=unit,
        state=decision.state,
        unconditional=not decision.deciding,
        deciding=[_deciding(fact) for fact in decision.deciding],
        reason=clipped(reason, REASON_MAX_CHARS),
    )


class RequirementRuling(DraftRequirementRuling, RuledClaim):
    """One ruled ASVS finding: a draft plus the critic's verdict.

    ``verdict`` arrives from :class:`~katra.claims.RuledClaim` and is the
    only thing the critic adds. STRIDE's ``confidence`` has no counterpart here:
    a framework that grades nothing has no rating to calibrate.
    """


class RequirementProposal(Proposal):
    """What a lane agent emits: a ruling that *names* its evidence.

    The neutral :class:`~katra.claims.Proposal` carries the title, the
    description, the element refs, the three evidence lists and the Candidate IDs.
    ASVS adds its ID
    key and nothing else, because it judges nothing else.

    ``affected_element_ids`` keeps the base's empty default rather than STRIDE's
    ``min_length=1``. Most ASVS requirements address a coding practice with no
    position in the graph, so a requirement naming no element is the ordinary
    case here rather than a defect.

    ``direction_and_kind`` is the one field the agent writes for both halves
    below, and code splits it into ``direction`` and ``needs_evidence``.

    ``direction`` is the agent's statement of which of the three things this
    draft is (ADR 0028): a ``gap`` the input states, a ``question`` the input
    does not settle, or a requirement ``excluded`` because the system has no
    such subject. The lane directs and the **Critic** rules; the field is the
    one place code can read a draft's direction before a critic does, and the
    fan-in drops a ``gap`` that rests on absence alone, because silence never
    confirms.

    ``needs_evidence`` is the second half of a ``question``: the kind of
    evidence that would settle it. ``prose`` means more of the same input would,
    so the claim stands and reads as a request the submitter can act on. Any
    other kind means this job cannot reach it at all, and the requirement
    becomes a **Scope Entry** rather than a claim. A ``gap`` and an ``excluded``
    carry the empty kind: a question names a kind, and nothing else does.

    **Judgement, except where code can tell.** Whether a description settles
    most requirements depends on what that description says: four
    requirements were ruled ``confirmed`` from prose only because the submission
    happened to describe CORS and to state that nothing rate-limited a caller.
    So the lane's kind decides, in a field a reader can disagree with. Code
    reads the kind as ``prose`` only where the answer is fixed: a requirement
    that asks for a document (:data:`~katra.frameworks.asvs.catalog.DOCUMENTATION_REQUIREMENTS`),
    and a question that cites an open fact, whose value the description could
    state (:meth:`DraftRequirementRuling.partition_proposals`).
    """  # noqa: W505

    model_config = ConfigDict(extra="forbid")

    # NARROWED CLOSED, AND OFF THE PROVIDER SCHEMA. A verb is half of what makes
    # two claims of an open set the same finding; this package's claims carry a
    # catalog requirement and compose their identity from that and the place, so
    # a verb here is a field nothing reads. :class:`~katra.claims.Claim`
    # says as much and left it optional, which is not the same as forbidden.
    #
    # A live sweep found 42 of 960 claims carrying one — `replay`, `impersonate`,
    # `abuse-grant` — and 30 of those in the OAuth lane alone. That is not noise
    # in a spare field: an agent reaching for an attacker action while ruling on
    # a requirement is answering a different framework's question, and the verb
    # is the visible half of it.
    #
    # ``SkipJsonSchema`` on the precedent :class:`~katra.claims.Severity`
    # sets: an agent is never handed the field, so it cannot fill it, and a value
    # arriving any other way is refused rather than carried.
    verb: SkipJsonSchema[None] = None
    requirement: str = Field(pattern=REQUIREMENT_KEY_PATTERN, max_length=10)
    # REQUIRED, WITH NO DEFAULT, AND THAT IS THE WHOLE MECHANISM. A structured
    # output model omits a field that carries a default, and a prompt alone does
    # not oblige it to answer; a required field does.
    #
    # One field holds the direction and, for a question, the kind of evidence
    # that would settle it, so a pair that disagrees cannot be written (#2356).
    # Code splits it into :attr:`direction` and :attr:`needs_evidence`, which
    # every reader reads, and the field itself is not dumped.
    direction_and_kind: DirectionAndKind = Field(exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _joined_from_two_fields(cls, data: Any) -> Any:
        """A proposal read back from state, or from a stored batch, spells the
        field as its two halves, as :meth:`model_dump` writes them."""
        if not isinstance(data, dict) or "direction_and_kind" in data:
            return data
        if "direction" not in data:
            return data
        rest = {
            key: value
            for key, value in data.items()
            if key not in ("direction", "needs_evidence")
        }
        direction, kind = data["direction"], data.get("needs_evidence", "")
        if (direction == "question") != bool(kind):
            raise ValueError(
                f"the draft titled {data.get('title')!r} says {direction!r} and"
                f" needs_evidence={kind!r}: a question names the kind of evidence"
                " that would settle it, and a gap or an exclusion names none"
            )
        return {
            **rest,
            "direction_and_kind": f"{direction}-{kind}" if kind else direction,
        }

    @computed_field  # type: ignore[prop-decorator]
    @property
    def direction(self) -> DraftDirection:
        """What the draft says of its requirement: ``gap``, ``question`` or
        ``excluded`` (ADR 0028)."""
        return cast(DraftDirection, self.direction_and_kind.split("-", 1)[0])

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_evidence(self) -> NeededEvidence:
        """For a ``question``, the kind of evidence that would settle it; ``""``
        for a ``gap`` or an ``excluded``."""
        _, _, kind = self.direction_and_kind.partition("-")
        return cast(NeededEvidence, kind)


class RequirementProposals(ProposalBatch):
    """What an ASVS lane agent node emits, narrowed to this package's proposal."""

    model_config = ConfigDict(extra="forbid")

    # A narrowing, which is the point of the wrapper; `list` is invariant, so
    # mypy reports the override. Sound here for the reason STRIDE's is: these
    # models are built by validation and read, never appended to.
    #
    # No length bound, for the reason `ProposalBatch` gives: `fan_in` carries
    # MAX_CLAIMS_PER_BATCH, so a narrowing cannot drop it.
    claims: list[RequirementProposal]  # type: ignore[assignment]


def _lane_proposals(catalog: Catalog, lane: str) -> type[RequirementProposals]:
    """The proposals one lane's node asks for: ``requirement`` narrowed to the keys
    of the lane's chapter, at every level (#2370).

    The enum is a schema fact and not a validator, on the rule the assertion
    predicates follow: a key outside it still validates as a
    :class:`RequirementProposal`, and :func:`~katra.evidence.known_proposals`
    drops and marks it. Every level, because the block keeps a ruling on a
    requirement above the job's level (see
    :meth:`RequirementAnalysis._level_coverage_issues`), and the graph is built once
    for every job's level.
    """
    keys: list[JsonValue] = [
        requirement.key for requirement in catalog.requirements_for(max(LEVELS), lane)
    ]
    suffix = lane.replace("-", "_")
    proposal = create_model(
        f"RequirementProposal_{suffix}",
        __base__=RequirementProposal,
        requirement=(
            Annotated[
                str,
                RequirementProposal.model_fields["requirement"],
                Field(json_schema_extra={"enum": keys}),
            ],
            ...,
        ),
    )
    return create_model(
        f"RequirementProposals_{suffix}",
        __base__=RequirementProposals,
        claims=(list[proposal], ...),  # type: ignore[valid-type]
    )


class RequirementRulingProposal(Ruling):
    """The critic's ruling on one draft, with nothing of this package's own.

    A ruling replaces no draft field in any package, and this one adds no
    judgement of its own, so it adds nothing to the neutral shape. It exists
    only so the wrapper below has an element type to narrow to.
    """

    model_config = ConfigDict(extra="forbid")


class RequirementRulings(RulingBatch):
    """What the ASVS critic and its re-ask emit."""

    model_config = ConfigDict(extra="forbid")

    ruled_record = RequirementRuling

    claims: list[RequirementRulingProposal]  # type: ignore[assignment]


class RequirementSummary(BlockSummary):
    """The neutral counts plus the one breakdown this record can be cut by.

    ``by_severity`` has no counterpart: a framework that grades nothing would
    carry a map that can only ever be empty.
    """

    by_chapter: dict[str, int] = Field(default_factory=dict)


def _scope_state(
    unit: str,
    refusal: ScopeRefusal | None,
    deferred: Mapping[str, str],
    ruled_out: Mapping[str, str],
) -> ScopeState:
    """Which of the four states one unlisted requirement is in.

    Order matters. A refused **Precondition** answers for every requirement in
    its own state — ``not-applicable`` when it refuted the system,
    ``undecidable`` when the input never said — so it wins over anything a
    lane said: a lane that never ran cannot have deferred anything, and if the
    two ever disagreed the precondition is the older and broader fact. After
    that a ruled-out requirement is one the package's own rules settled, a
    deferred requirement is one this job could not settle, and everything
    else is ``not-raised``: no lane filed on it, and nothing here says why.
    """
    if refusal is not None:
        return refusal.state
    if unit in ruled_out:
        return "not-applicable"
    return "needs-other-evidence" if unit in deferred else "not-raised"


class RequirementAnalysis(FrameworkAnalysis):
    """The report block one ASVS analysis fills.

    ``level`` is the one field ASVS adds to the neutral block, and it makes the
    block self-contained. A reader holding this block alone can tell which
    requirement set produced the answer, and the block's own checks can verify
    that every requirement in that set appears exactly once. The value arrives
    from the job's own options, which the report also carries on ``job``.

    **The block reports no pass and says so.** ``disclaimer`` carries the
    package's own text, and the word compliance appears in neither: a
    level-filtered run rules on the cumulative set the standard defines for that
    level and on nothing above it, which is a partial verification and not a
    compliance result, and this service rules applicability rather than
    conformance.
    """

    #: The catalog of the framework, in the class of each one.
    catalog: ClassVar[Catalog]

    summary: RequirementSummary
    level: RequirementLevel

    @classmethod
    def summarize(cls, claims, rejected_claims) -> RequirementSummary:
        """The summary of the block, computed from its contents."""
        summary = cast(type[RequirementSummary], cls.model_fields["summary"].annotation)
        return summary(
            **build_block_summary(claims, rejected_claims).model_dump(),
            by_chapter=Counter(claim.chapter for claim in claims),
        )

    def all_claims(self) -> tuple[RequirementRuling, ...]:
        """The three arrays, typed as the fields that narrowed them."""
        return cast(tuple[RequirementRuling, ...], super().all_claims())

    @classmethod
    def scope_entries(
        cls,
        *,
        lanes: Sequence[str],
        claims: Sequence[RuledClaim],
        options: Mapping[str, Any],
        refusal: ScopeRefusal | None,
        deferred: Mapping[str, str],
        ruled_out: Mapping[str, str],
        ruled_in: Mapping[str, str],
    ) -> list[ScopeEntry]:
        """Every requirement in the selected level this block raised no claim about.

        **The unit is a requirement, not a lane.** The neutral default answers in
        lanes because a lane is the only unit the service knows without reading a
        catalog it does not own. This kind has one, so it answers in the standard's
        own units. A reader of the report then sees each requirement that does
        not apply.

        Two shapes, by whether the precondition let the lanes run:

        * refused — every requirement in the level carries the precondition's
          own state and reason: ``not-applicable`` for a refuted system,
          ``undecidable`` for an input that never said.
        * satisfied — every requirement no claim, deferral or rule covers is
          ``not-raised``: no lane filed on it, which is all the block knows.
          Where the applicability rule applied the unit, the entry says so in
          its reason, so the row reads as a gap in the output and not as an
          open question.
        """
        del lanes
        # Through the package's own options model rather than by reading the key,
        # so the one declaration of what a level is decides here too.
        level = RequirementOptions.model_validate(options).level
        ruled = {claim.unit_of(claim) for claim in claims if claim.rules_on_unit()}
        return [
            ScopeEntry(
                unit=requirement.id,
                state=_scope_state(requirement.id, refusal, deferred, ruled_out),
                reason=(refusal.reason if refusal else "")
                or ruled_out.get(requirement.id, "")
                or (
                    deferral_reason(deferred[requirement.id])
                    if requirement.id in deferred
                    else ""
                )
                or (RULED_IN_UNRAISED_REASON if requirement.id in ruled_in else ""),
                needs=(
                    ""
                    if refusal or requirement.id in ruled_out
                    else deferred.get(requirement.id, "")
                ),
            )
            for requirement in cls.catalog.requirements_for(level)
            if refusal or requirement.id not in ruled
        ]

    def block_issues(self, known_element_ids):
        """The neutral checks, plus this block's own two.

        The completeness check is what makes *every requirement appears*
        mechanical rather than editorial: every requirement in the selected level
        is either ruled on by a claim or listed in ``scope``. It runs on the
        block alone, because ``level`` is on the block.

        **Every issue here is fatal, so every issue here must be the service's
        own.** An issue on this list raises out of the report validator and fails
        the whole job — after every node has been paid for — so a check that an
        *agent* can trip does not belong on it. That is the line ADR 0009 drew for
        a bad evidence reference and the one STRIDE's lane numbering already sits
        behind: an agent's slip loses its entry and never fails the run. See
        :meth:`_level_coverage_issues` for the one this rules out.
        """
        return [
            *super().block_issues(known_element_ids),
            *self._summary_breakdown_issues(),
            *self._chapter_agreement_issues(),
            *self._level_coverage_issues(),
        ]

    def _summary_breakdown_issues(self) -> list[str]:
        """The one breakdown is this block's own claims, recounted."""
        recount = self.summarize(self.claims, self.rejected_claims)
        if self.summary.by_chapter == recount.by_chapter:
            return []
        return [
            f"summary.by_chapter does not match the {self.framework} analysis's own contents"
        ]

    def _chapter_agreement_issues(self) -> list[str]:
        """A claim's ID and its ``chapter`` field name the same chapter.

        **Fatal because it is the service's own, and it is the one this block
        can be sure of.** Both values come from one call:
        :func:`~katra.evidence.resolve_proposals` composes the ID from
        the lane's chapter number and stamps ``chapter`` from the same lane, so
        an agent cannot separate them and a disagreement here can only mean this
        code got it wrong. That is exactly the standing
        :meth:`block_issues` requires, and it is why this sits beside the
        coverage check rather than being dropped and marked like an unknown
        requirement is.

        Worth checking rather than trusting, because a report payload is
        validated from outside this build too: the package's own comment says
        the chapter appears in the ID, in the lane and in the record "from one
        call, so the three cannot disagree", and this is what reads that back.
        A claim whose ID says chapter 11 and whose record says
        ``authentication`` files a cryptography ruling under the wrong lane's
        summary and the wrong chapter's coverage.

        A claim whose ID does not resolve at all is left alone; that is what
        ``_level_coverage_issues`` and the identity checks above already see.
        """
        issues = []
        for claim in self.all_claims():
            requirement = claim.unit_of(claim)
            if not requirement:
                continue
            # Indexed rather than fetched with a default: the closed set of
            # `chapter` is the lanes of this catalog, so a miss here is
            # impossible and a branch for one would be unreachable.
            expected = self.catalog.numbers[claim.chapter]
            if requirement.split(".")[0] != f"V{expected}":
                issues.append(
                    f"claim {claim.id!r} resolves to {requirement} but its"
                    f" chapter field says {claim.chapter!r} (V{expected})"
                )
        return issues

    def _level_coverage_issues(self) -> list[str]:
        """Every requirement in the level appears once, and ``scope`` holds no other.

        **Only what the service builds is checked.** ``scope`` is composed by
        :meth:`scope_entries` from the catalog and the claims, so each finding
        below can only mean this code got it wrong — which is what makes them
        safe to raise on.

        **A claim naming a requirement outside the level is deliberately not an
        issue.** It is the one thing on this block a lane agent can get wrong on
        its own: the prompt asks it to rule on its chapter at the level the scope
        line names, and an agent that reaches one requirement further has filed a
        real ruling about a real requirement. Failing the report would throw away
        that finding and the work of every other lane with it, to enforce a boundary
        the reader can already see — ``level`` is on the block and the selection
        is on the job. So the claim rides, and the level still says what was
        asked for.
        """
        expected = {req.id for req in self.catalog.requirements_for(self.level)}
        every = self.all_claims()
        named = {claim.unit_of(claim) for claim in every}
        # Appearing and being answered are two facts. A draft the critic sent
        # back for its lane or as a duplicate still appears, in the audit array,
        # and answers nothing — so its requirement is listed in ``scope`` as
        # well, and that pair is not a duplication. A requirement of
        # such a draft that a stored block does not list still appears once.
        ruled = {claim.unit_of(claim) for claim in every if claim.rules_on_unit()}
        listed = {entry.unit for entry in self.scope}
        issues = []
        missing = sorted(expected - named - listed)
        if missing:
            issues.append(
                f"level {self.level} requirements appear in neither the claims nor"
                f" scope: {missing}"
            )
        both = sorted(ruled & listed)
        if both:
            issues.append(f"requirements appear in both the claims and scope: {both}")
        stray = sorted(listed - expected)
        if stray:
            issues.append(
                f"scope names requirements outside level {self.level}: {stray}"
            )
        return issues


def requirement_framework(folder: Folder) -> tuple[FrameworkPackage, FrameworkSchemas]:
    """The package and the answer shapes of the requirement framework of ``folder``.

    The lanes of the catalog are the closed set of the chapters, and each type holds
    the catalog, so two frameworks of the kind read nothing of each other.
    """
    catalog = folder.catalog
    if catalog is None:
        raise FrameworkPackageError(f"the folder of {folder.name} has no catalog")
    lane: Any = Literal.__getitem__(tuple(catalog.numbers))
    draft = built(DraftRequirementRuling, chapter=(lane, ...))
    draft.catalog = catalog
    draft.QUESTION_LINES = catalog.lines
    ruled = built(RequirementRuling, draft)
    rulings = built(RequirementRulings)
    rulings.ruled_record = ruled
    title = folder.name.capitalize()
    summary = built(
        RequirementSummary,
        name=f"{title}Summary",
        by_chapter=(dict[lane, int], Field(default_factory=dict)),
    )
    # The three arrays of the block hold one type.
    rows: Any = (list[ruled], Field(default_factory=list))  # type: ignore[valid-type]
    block = built(
        RequirementAnalysis,
        name=f"{title}Analysis",
        claims=rows,
        mitigated_claims=rows,
        rejected_claims=rows,
        summary=(summary, ...),
    )
    block.catalog = catalog
    package = packaged(
        folder,
        record=draft,
        id_template=f"{catalog.id_prefix}{{prefix}}.{{key}}",
        lane_field="chapter",
        options=RequirementOptions,
        bands=BANDS,
        rank=lambda claim: draft.unit_band(draft.unit_of(claim)),
        control_unit_of=draft.unit_of,
    )
    return package, FrameworkSchemas(
        proposals=RequirementProposals,
        rulings=rulings,
        block=block,
        key_field="requirement",
        lane_proposals=cache(partial(_lane_proposals, catalog)),
    )
