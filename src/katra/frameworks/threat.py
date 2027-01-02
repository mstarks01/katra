"""The finding kind ``threat``: an attack that an action makes at a place.

A :class:`~katra.claims.Claim` carries what the service constructs and
what identifies it. Everything here is what a framework of this kind *judges*: the
category, the severity band, the countermeasures, and the critic's confidence.

The layering is ``Claim`` -> :class:`DraftThreat` -> :class:`Threat`, where
``Threat`` also inherits :class:`~katra.claims.RuledClaim` so that
``verdict`` arrives from the neutral side rather than being declared twice.

**The folder of a framework gives two values**: its lanes, which are the categories
of a threat, and the lanes that each verb may be filed in
(:mod:`katra.frameworks.folder`). :func:`threat_framework` narrows the classes here
to them. The verbs, the attacker positions, the severity matrix, the claim ID and
each check of a proposal belong to the kind.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    create_model,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from katra.actions import ActionVerb
from katra.bands import Band, band_of
from katra.claims import (
    CONDITIONAL_GROUNDS,
    MAX_ELEMENTS_PER_PROPOSAL,
    REASON_MAX_CHARS,
    SEVERITY_ORDER,
    TITLE_MAX_CHARS,
    AnalysisMarks,
    BlockSummary,
    Claim,
    FrameworkAnalysis,
    InvalidProposal,
    MissingMitigation,
    Mitigation,
    Proposal,
    ProposalBatch,
    Rating,
    RuledClaim,
    Ruling,
    RulingBatch,
    Severity,
    SeverityLevel,
    build_block_summary,
    derive_severity_level,
)
from katra.frameworks import FrameworkPackage, FrameworkSchemas
from katra.frameworks.folder import Folder, packaged
from katra.system_model import is_zone

__all__ = [
    "ArchivedThreatProposal",
    "ArchivedThreatProposals",
    "AttackerPosition",
    "DraftThreat",
    "RecommendationReading",
    "Threat",
    "ThreatAnalysis",
    "ThreatProposal",
    "ThreatProposals",
    "ThreatRuling",
    "ThreatRulings",
    "threat_framework",
]

#: Where the attacker of a threat stands when it acts. A verb and a
#: place do not decide a threat's mechanism: a storage copy of a config store
#: and code that runs in the store's reader are two threats with one verb at one
#: place, and encryption at rest stops only the first. The position tells them
#: apart, so the scorer can hold a draft to the position a reference rests on.
#:
#: * ``outside`` reaches the target only through an interface the target
#:   exposes, also with a credential it took from an element.
#: * ``on-path`` observes or alters the traffic of a flow.
#: * ``storage-copy`` holds a copy of a store's media, backup or snapshot.
#: * ``in-component`` runs code in a modelled element, or controls its host, and
#:   acts with that element's access.
#: * ``authorized-principal`` is a legitimate account that acts beyond its purpose.
AttackerPosition = Literal[
    "outside",
    "on-path",
    "storage-copy",
    "in-component",
    "authorized-principal",
]

#: The ``str.format`` template the IDs of a threat are composed from, with the
#: lane's prefix and the proposal's own key. Repo-authored and never
#: caller-supplied, so no agent value walks an attribute through ``format``.
#:
#: The two-digit field caps a lane at 99 findings, and that cap is a fact about
#: **this kind**: ``id`` has no grammar that each kind shares.
ID_FORMAT = "{prefix}-{key:02d}"

#: The largest ``sequence`` :data:`ID_FORMAT` can render without widening. Sits
#: here beside the format it is a property of. :class:`ThreatProposals` numbers
#: a lane's drafts up to it and drops each draft past it.
MAX_SEQUENCE = 99


#: The attacker position a verb fixes by its own definition (#2369): an
#: interception or an alteration in transit is done on the path between two
#: ends. Code writes these. ``abuse-grant`` is not here: its grant may be used
#: by its holder or by whoever has taken the holder's place, so the verb does
#: not fix where the attacker stands. **A table, checked against the corpus**:
#: ``tests/test_stride_lanes_of_verb.py`` fails if a ruled position disagrees
#: with it.
# partial: the lane agent decides the position of each other verb
POSITION_OF_VERB: Mapping[ActionVerb, AttackerPosition] = MappingProxyType(
    {
        "intercept": "on-path",
        "alter-in-transit": "on-path",
    }
)


#: The confidence of a threat that rests on an open fact: the critic's text
#: rates it so, and code writes it on each such ruling.
CONDITIONAL_CONFIDENCE: Rating = "low"


class DraftThreat(Claim):
    """One draft STRIDE finding: a claim plus what this framework judges.

    Everything a category agent's proposal establishes and nothing it may rule
    on — ``verdict`` and ``confidence`` are the critic's, and appear only once a
    draft is promoted to a :class:`Threat`. This is the shape the prompt
    exemplars are lint-parsed against.

    **Built by the service, never emitted by an agent.** An agent answers in
    :class:`ThreatProposal`, which names its evidence rather than serializing
    it, and :func:`~katra.evidence.resolve_proposals` constructs this
    from that answer. So a ``grounds`` list here is code's own output: every
    entry either came out of the evidence catalog whole or is a quote assembled
    from the two fields an agent supplied, and neither route can express a
    mis-shaped :class:`~katra.claims.Ground`.

    ``affected_element_ids`` is narrowed to ``min_length=1`` here where the base
    allows it to be empty. Every STRIDE finding is about something in the graph
    — that is what STRIDE-per-element *means* — so a threat naming no element is
    a defect rather than a legal shape for this framework. A threat naming only
    trust zones is refused for the same reason (:meth:`untargeted`, ADR 0097).
    """

    model_config = ConfigDict(extra="forbid")

    #: The lane, as a closed set in the class of each framework.
    category: str
    #: The lanes each verb may be filed in, from the folder of the framework.
    lanes_of_verb: ClassVar[Mapping[ActionVerb, tuple[str, ...]]]
    affected_element_ids: list[str] = Field(
        min_length=1, max_length=MAX_ELEMENTS_PER_PROPOSAL
    )
    #: Required here where the base allows ``None``. Threats are an open
    #: set with no catalog identifier behind them, so two of them are the same
    #: finding when they name one action against one place — and a threat that
    #: names no action leaves the first half of that unanswerable.
    verb: ActionVerb
    #: The agent's choice, required on :class:`ThreatProposal`. ``None`` only on
    #: a draft that a run's archive holds with no position, which states no
    #: position and so matches no reference that a person ruled a position on.
    attacker_position: AttackerPosition | None = None
    severity: Severity
    mitigations: list[Mitigation] = Field(default_factory=list)

    @field_validator("affected_element_ids")
    @classmethod
    def _names_a_target(cls, element_ids: list[str]) -> list[str]:
        if reason := cls.untargeted(element_ids):
            raise ValueError(reason)
        return element_ids

    @classmethod
    def untargeted(cls, element_ids: Sequence[str]) -> str:
        """A threat that names only trust zones, with the zones it names.

        A zone is the context a threat sits in, so the threat's targets drop it
        (:func:`~katra.claim_identity.endpoint_targets`). A threat naming
        only zones has an empty target set, and two of them at different zones
        are then one finding (ADR 0097). An empty list is ``min_length``'s
        refusal, so it is not repeated here.
        """
        if not element_ids or not all(is_zone(one) for one in element_ids):
            return ""
        return (
            f"names only trust zones ({', '.join(repr(one) for one in element_ids)});"
            " a threat names an element or a flow it acts on, and a zone"
            " is only the context it sits in"
        )

    @classmethod
    def claim_marks(cls, drafts: Sequence[Claim]) -> AnalysisMarks:
        """Marks for threats offering no countermeasure and no reason for none.

        The prompt licenses an empty ``mitigations`` for exactly one case — the
        threat is conditional on an ``unknown`` and no countermeasure can be
        named without first learning that fact — and the branch rule makes that
        case recognizable: a threat triggered by an unknown carries an
        ``unknown-attribute`` ground, because the trigger dictates the branch. So
        the licensed empty and the unlicensed one are told apart by the draft's
        own grounds, with no judgement asked of anybody.

        Which grounds are conditional is
        :data:`~katra.claims.CONDITIONAL_GROUNDS`, read rather than
        spelled here: an open assertion row licenses the empty
        for the same reason an unstated attribute does, and a set written out
        at this seam would answer for one and not the other.

        ``absent-attribute`` is deliberately outside that set, though it names
        the same two fields. A control the submitter said is *not there* is a
        fact already in hand, and "put the control in" is a countermeasure the
        agent can always name — so a threat resting on one and offering nothing
        is the unlicensed empty, which is exactly what this mark is for.
        """
        return AnalysisMarks(
            missing_mitigations=[
                MissingMitigation(claim_id=draft.id)
                for draft in drafts
                if isinstance(draft, DraftThreat)
                and not draft.mitigations
                and not any(
                    ground.kind in CONDITIONAL_GROUNDS for ground in draft.grounds
                )
            ]
        )

    @classmethod
    def misfiled(cls, draft: Claim) -> str:
        """A draft whose verb no threat in its lane takes, with the lanes that do.

        The folder names the lanes, so the text is cut to the limit of a reason.
        """
        if not isinstance(draft, DraftThreat):
            return ""
        lanes = cls.lanes_of_verb[draft.verb]
        if draft.category in lanes:
            return ""
        return (
            f"the verb {draft.verb!r} is filed in {draft.category}, and it belongs to"
            f" {' or '.join(lanes)}"
        )[:REASON_MAX_CHARS]

    @classmethod
    def settled_by_grounds(cls, draft: Claim) -> Ruling | None:
        """The neutral ruling, as a :class:`ThreatRuling` rated ``low``.

        The critic's confidence rule already says what a threat resting on an
        ``unknown`` earns, so the ruling code writes carries that rating.
        """
        ruling = super().settled_by_grounds(draft)
        if ruling is None:
            return None
        return ThreatRuling(
            id=ruling.id, verdict=ruling.verdict, confidence=CONDITIONAL_CONFIDENCE
        )


class RecommendationReading(BaseModel):
    """What the critic made of a threat's recommendations, as its own fact.

    **Separate from the verdict, and it never decides one.** A recommendation
    that reads well does not make an unsupported threat hold, and flawed advice
    does not make a sound threat go away, so this sits beside
    :class:`~katra.claims.Verdict` rather than inside it. The
    critic's text says the same thing in the words a model reads.

    **Absence is a third answer, not a synonym for sound.** ``None`` on a
    surviving threat says the critic did not read the advice, which a bare
    boolean cannot tell apart from a critic that read it and approved. A
    rejected threat's recommendations need
    no reading, so ``None`` is the ordinary answer there.

    One reading per ruling rather than one per mitigation. A threat's
    recommendations are read together and a list of them is one answer to one
    question; asking a model to index into a list it was shown is a spelling it
    gets wrong, and an index nobody can resolve is worse than a sentence
    naming the recommendation in words.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: Does every recommendation on this threat address it and would it close it?
    sound: bool
    #: What the advice misses, where it does not. Free of any rule binding it to
    #: ``sound``: the critic's text asks for one on an unsound reading, and a
    #: missing sentence is a thin record rather than output the service should
    #: use a re-ask on. Empty is the ordinary value on a sound reading.
    note: str = Field(default="", max_length=REASON_MAX_CHARS)


class Threat(DraftThreat, RuledClaim):
    """One ruled STRIDE finding, traceable to the elements it affects.

    A draft plus the critic's judgements. ``verdict`` arrives from
    :class:`~katra.claims.RuledClaim` — both parents derive from
    ``Claim``, so Pydantic resolves the field order without ambiguity — and
    ``confidence`` and ``recommendation`` are the ruling fields that are
    STRIDE's alone.
    """

    #: The critic's rating of how firmly the threat is grounded in model facts.
    #: ``None`` only on a lane rejection code wrote for a draft the critic left
    #: unruled (:func:`~katra.critic.complete_rulings`).
    confidence: Rating | None = None
    #: The critic's reading of this threat's ``mitigations``, or ``None`` where
    #: it made none. Carried into the report because a reader acting on a
    #: recommendation is who the reading is for; the report is where the advice
    #: already sits, and a judgement on it that reached no reader would be a
    #: fact with nobody to act on it.
    recommendation: RecommendationReading | None = None

    @model_validator(mode="after")
    def _rated_unless_a_lane_rejection(self) -> Self:
        if self.confidence is None and self.verdict.rejected_because != "lane":
            raise ValueError(
                "a threat carries a confidence unless code rejected it for its lane"
            )
        return self

    @model_validator(mode="after")
    def _no_reading_on_a_rejection(self) -> Self:
        # The critic reads the advice only on a threat that survived, so a
        # reading on a rejected one is advice nobody will act on.
        if self.verdict.status == "rejected":
            self.recommendation = None
        return self


class ThreatProposal(Proposal):
    """What a category agent emits: a finding that *names* its evidence.

    The neutral :class:`~katra.claims.Proposal` carries the title, the
    description, the element refs, the three evidence lists and the Candidate IDs.
    STRIDE adds its
    own ID key and its own judgement fields.
    """

    model_config = ConfigDict(extra="forbid")

    # The draft's place in its lane, which code writes and the agent never
    # sees. There is one node per category and the lane is the graph's
    # fact, so :func:`~katra.evidence.resolve_proposals` composes the ID from
    # the lane and this number. :class:`ThreatProposals` sets it from the
    # draft's place in the batch, because a number the agent counted can
    # repeat, and :func:`~katra.fan_in.drop_duplicate_ids` drops a repeated ID.
    # Kept out of the JSON schema, so the provider never asks for it; a value
    # an agent writes anyway is replaced.
    sequence: SkipJsonSchema[int] = 0
    affected_element_ids: list[str] = Field(
        min_length=1, max_length=MAX_ELEMENTS_PER_PROPOSAL
    )

    @field_validator("affected_element_ids")
    @classmethod
    def _names_a_target(cls, element_ids: list[str]) -> list[str]:
        # The draft's own rule, so a proposal that validates resolves into a
        # draft that validates.
        if reason := DraftThreat.untargeted(element_ids):
            raise ValueError(reason)
        return element_ids

    # Narrowed with :class:`DraftThreat`'s, and for the reason that class gives:
    # a proposal that validates must resolve into a draft that validates. The
    # agent picks from the closed vocabulary; an unrecognised verb is refused by
    # the response schema before the node returns, not by a check afterwards.
    verb: ActionVerb
    attacker_position: AttackerPosition
    severity: Severity
    mitigations: list[Mitigation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _position_the_verb_fixes(self) -> Self:
        """The position :data:`POSITION_OF_VERB` gives the verb, whatever the
        agent wrote (#2369)."""
        fixed = POSITION_OF_VERB.get(self.verb)
        if fixed is not None:
            self.attacker_position = fixed
        return self


class ThreatProposals(ProposalBatch):
    """What a category agent node emits, narrowed to STRIDE's own proposal.

    The wrapper and its ``claims`` field are
    :class:`~katra.claims.ProposalBatch`'s, for the schema-compiler
    reasons that class documents. All this adds is the element type.

    **The field is ``claims``, not ``threats``**, whatever the package calls
    its findings: one shared
    ``analyze.md`` asks every registered framework's lane agents for the same
    object, and a second framework filing "threats" would be answering in a word
    its own claims are not. The rename costs one line in that prompt and is
    inside the ``schema_version`` 3.0 break either way.
    """

    model_config = ConfigDict(extra="forbid")

    # A narrowing, which is the point of the wrapper, and which mypy reports as
    # an incompatible override because `list` is invariant. Sound here: these
    # models are built by validation and read, never handed to base-class code
    # that would append a wider element to them.
    #
    # No length bound, for the reason `ProposalBatch` gives: `fan_in` carries
    # MAX_CLAIMS_PER_BATCH, so a narrowing cannot drop it.
    claims: list[ThreatProposal]  # type: ignore[assignment]

    @model_validator(mode="after")
    def _number_by_place(self) -> Self:
        """Number each draft by its place in the lane, and drop those past the cap.

        Code holds the order the agent wrote its drafts in, so the number is
        that order and not a count the agent kept. A batch read back from state
        is already numbered and capped, so a second pass changes nothing.

        A draft past :data:`MAX_SEQUENCE` has no ID :data:`ID_FORMAT` can
        render, so it goes to ``invalid`` under its place in the emission, as a
        draft that fails its schema does. Each kept draft is a copy, so a
        caller's own proposal objects keep the values they had.
        """
        emitted = len(self.claims) + len(self.invalid)
        failed = {entry.index for entry in self.invalid}
        places = [index for index in range(emitted) if index not in failed]
        past = [
            InvalidProposal(
                index=place,
                scalars={"title": proposal.title[:TITLE_MAX_CHARS]},
                error=(
                    f"sequence: a lane numbers at most {MAX_SEQUENCE} drafts,"
                    f" and this is draft {position}"
                ),
            )
            for position, (place, proposal) in enumerate(
                zip(places, self.claims, strict=True), start=1
            )
            if position > MAX_SEQUENCE
        ]
        self.claims = [
            proposal.model_copy(update={"sequence": position})
            for position, proposal in enumerate(self.claims[:MAX_SEQUENCE], start=1)
        ]
        self.invalid = sorted([*self.invalid, *past], key=lambda entry: entry.index)
        return self


class ArchivedThreatProposal(ThreatProposal):
    """A :class:`ThreatProposal` read back from a run's archive.

    A run's archive may hold a proposal with no ``attacker_position``: the run
    stored no position, and the record says so with ``None``, as :class:`DraftThreat`
    does. The agent's own schema stays :class:`ThreatProposal`, which requires
    the field, so only a read of stored output takes this one.
    """

    attacker_position: AttackerPosition | None = None  # type: ignore[assignment]

    @model_validator(mode="after")
    def _position_the_verb_fixes(self) -> Self:
        """The stored position as the run wrote it: a record of what was stored
        writes nothing the run did not."""
        return self


class ArchivedThreatProposals(ThreatProposals):
    """A lane's stored batch, read with :class:`ArchivedThreatProposal`."""

    claims: list[ArchivedThreatProposal]  # type: ignore[assignment]


class ThreatRuling(Ruling):
    """The critic's ruling on one draft, with STRIDE's two extra judgements.

    It carries no severity. The lane agent's rating stands as written: on the
    four archived Baselines, 34 of the critic's 45 changes to a matched
    claim's rating moved it further from the reference (QA-2026-09-24-02-E13).
    """

    model_config = ConfigDict(extra="forbid")

    confidence: Rating
    #: The critic's reading of the draft's ``mitigations``. Optional, because a
    #: rejected threat's recommendations need none and because a reading is a
    #: judgement rather than a shape the node should fail on; ``None`` reaching
    #: a surviving threat is a critic that did not look, which the eval
    #: measures rather than the service refusing.
    recommendation: RecommendationReading | None = None

    def rated_as_conditional(self) -> Self:
        """:data:`CONDITIONAL_CONFIDENCE`, whatever the critic rated."""
        return self.model_copy(update={"confidence": CONDITIONAL_CONFIDENCE})


class ThreatRulings(RulingBatch):
    """What the critic and its re-ask emit, narrowed to STRIDE's own ruling.

    Separate from :class:`ThreatProposals` because the element type differs. See
    :class:`~katra.claims.ProposalBatch` for why the wrapper exists at
    all and why its field is spelled ``claims`` on both.
    """

    model_config = ConfigDict(extra="forbid")

    claims: list[ThreatRuling]  # type: ignore[assignment]  # narrowed; see ThreatProposals


class ThreatSummary(BlockSummary):
    """The neutral counts plus the two breakdowns STRIDE's record can be cut by.

    A framework that grades nothing declares neither of these, which is why they
    are here rather than on the base: a ``by_severity`` map over claims with no
    severity is a field that can only ever be empty.
    """

    by_category: dict[str, int] = Field(default_factory=dict)
    #: Every claim the block carries, by band. **Both verdicts**: a block's
    #: claims are the confirmed and the ``needs-info`` together, since only a
    #: rejected claim moves to the other array.
    by_severity: dict[SeverityLevel, int] = Field(default_factory=dict)
    #: The confirmed half of the map above, so "three critical" cannot read as
    #: three settled findings when two of them are open questions. The rubric
    #: rates a claim resting on an unstated control *as if the control were
    #: absent* — deliberately, and conservatively — so a conditional claim can
    #: reach the top band on a control nobody described. Pooling the two hid
    #: exactly that. The remainder is the conditional count, and a reader
    #: subtracts rather than being handed a third map that could disagree.
    by_severity_confirmed: dict[SeverityLevel, int] = Field(default_factory=dict)


class ThreatAnalysis(FrameworkAnalysis):
    """The report block one STRIDE analysis fills.

    Narrows the three claim arrays to :class:`Threat` and the summary to
    :class:`ThreatSummary`, and adds the one mark that is about a STRIDE
    judgement rather than about a claim's evidence: a threat offering no
    countermeasure and no reason for offering none. A framework that recommends
    nothing has no such mark to carry, which is why it is here and not on the
    base.
    """

    summary: ThreatSummary
    missing_mitigations: list[MissingMitigation] = Field(default_factory=list)

    @classmethod
    def summarize(cls, claims, rejected_claims) -> ThreatSummary:
        """The summary of the block, computed from its contents.

        The three neutral counts come from :func:`build_block_summary`, so the
        envelope's per-block recount and this cannot disagree about them.
        """
        summary = cast(type[ThreatSummary], cls.model_fields["summary"].annotation)
        confirmed = [one for one in claims if one.verdict.status == "confirmed"]
        return summary(
            **build_block_summary(claims, rejected_claims).model_dump(),
            by_category=Counter(one.category for one in claims),
            by_severity=Counter(map(_level, claims)),
            by_severity_confirmed=Counter(map(_level, confirmed)),
        )

    def block_issues(self, known_element_ids):
        """The neutral checks, plus the mark and the breakdowns of this kind."""
        return [
            *super().block_issues(known_element_ids),
            *self._claim_mark_issues(self.missing_mitigations, "missing mitigation"),
            *self._summary_breakdown_issues(),
        ]

    def _summary_breakdown_issues(self) -> list[str]:
        """The two breakdowns are this block's own claims, recounted."""
        recount = self.summarize(self.claims, self.rejected_claims)
        return [
            f"summary.{field} does not match the {self.framework} analysis's own contents"
            for field in ("by_category", "by_severity")
            if getattr(self.summary, field) != getattr(recount, field)
        ]


class ThreatOptions(BaseModel):
    """The job-level values this kind needs, of which there are none.

    A declared empty model rather than an absent member, so a selection that gives
    only the name is complete, and ``extra="forbid"`` refuses an option that a
    caller invented.
    """

    model_config = ConfigDict(extra="forbid")


def _level(threat: Claim) -> SeverityLevel:
    """The severity band of a threat, from the matrix."""
    severity = cast(DraftThreat, threat).severity
    return derive_severity_level(severity.likelihood, severity.impact)


def _rank(claim: Claim) -> Band:
    """A threat's severity band: a critical threat first."""
    return band_of(SEVERITY_ORDER, _level(claim))


def _control_unit_of(claim: Claim) -> str:
    """A threat's lane, which is the finest unit a method with no catalog offers."""
    return cast(DraftThreat, claim).category


def _built(
    base: type[BaseModel],
    *narrowed: type[BaseModel],
    name: str = "",
    doc: str | None = None,
    **fields: Any,
) -> Any:
    """``base`` with ``fields`` narrowed, under ``name`` and ``doc`` or its own.

    ``narrowed`` holds each built class that it also inherits. A JSON schema states
    the name, the docstring and the order of the fields.
    """
    return create_model(
        name or base.__name__,
        __base__=(*narrowed, base),
        __module__=__name__,
        __doc__=doc or base.__doc__,
        **fields,
    )


def threat_framework(folder: Folder) -> tuple[FrameworkPackage, FrameworkSchemas]:
    """The package and the answer shapes of the threat framework of ``folder``.

    The lanes of the folder are the closed set of the categories. No answer shape of
    a model holds a category, because the service knows the lane of each agent.
    """
    lane: Any = Literal.__getitem__(tuple(folder.file.lanes))
    draft = _built(DraftThreat, category=(lane, ...))
    draft.lanes_of_verb = MappingProxyType(folder.file.lanes_of_verb)
    ruled = _built(Threat, draft)
    rulings = _built(ThreatRulings)
    rulings.ruled_record = ruled
    title = folder.name.capitalize()
    summary = _built(
        ThreatSummary,
        name=f"{title}Summary",
        by_category=(dict[lane, int], Field(default_factory=dict)),
    )
    # The three arrays of the block hold one type.
    rows: Any = (list[ruled], Field(default_factory=list))  # type: ignore[valid-type]
    block = _built(
        ThreatAnalysis,
        name=f"{title}Analysis",
        doc=(ThreatAnalysis.__doc__ or "").replace(
            ThreatSummary.__name__, summary.__name__
        ),
        claims=rows,
        mitigated_claims=rows,
        rejected_claims=rows,
        summary=(summary, ...),
    )
    package = packaged(
        folder,
        record=draft,
        id_template=ID_FORMAT,
        lane_field="category",
        options=ThreatOptions,
        bands=SEVERITY_ORDER,
        rank=_rank,
        control_unit_of=_control_unit_of,
    )
    return package, FrameworkSchemas(
        proposals=ThreatProposals,
        rulings=rulings,
        block=block,
        key_field="sequence",
        lane_proposals=lambda _: ThreatProposals,
    )
