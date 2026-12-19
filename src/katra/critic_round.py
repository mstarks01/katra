"""One framework's Critic round: the view, the check, the re-ask and the claims.

A **Critic** pass is one model call for each batch of drafts, of the size
the package sets (:attr:`~katra.frameworks.FrameworkPackage.critic_batch_size`), and the graph may run two passes: the first
pass and one bounded re-ask. Everything code does around those calls is this
module. :class:`CriticRound` holds what the **Fan-In** produced for one
framework as one value, the drafts, the marks and the job's assertion catalog,
so no caller can hand the Critic fewer facts than the first pass read. From
that value it builds the view the Critic reads, checks the rulings the Critic
returns, builds what the re-ask reads, merges the re-ask onto the first pass
and turns an accepted set into claims.

The round ends in one of three outcomes. :class:`Accepted` carries the claims
and the rejected claims the block holds. :class:`Reask` carries what the
re-ask reads: the problems, the roster, the drafts it must read, the first
pass as the critic emitted it, and the first pass it is merged onto.
:class:`Failed` carries the problems a second look still did not reconcile.
The graph node parks what an outcome carries and takes the edge it names, and
decides nothing else.

:meth:`CriticRound.batches` splits the drafts into batches, and
:meth:`CriticRound.joined` joins the answers of the batches into one ruling
set, in draft order. The checks then read that one set, because each check
reads each ruling against its own draft, and no check compares two drafts.

The module also says what each batch's call reads (:func:`critic_requests`,
:func:`recritic_requests`) and renders it, instruction and user turn, as ADK
renders it from session state (:func:`rendered_request`). The graph's review
nodes send those requests. The two critic replays call :func:`critic_request`,
and the re-ask replay calls :func:`recritic_request`, over the same readers, so
none copies the batch split, the prompt join, the placeholder substitution or
the state templating.

The primitives this module calls, :func:`~katra.critic.critic_view`,
:func:`~katra.critic.review_issues`,
:func:`~katra.critic.merge_retry` and
:func:`~katra.critic.assemble_claims`, have no other caller.
``tests/test_one_reader_lints.py`` refuses a second one.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from google.genai import types

from katra.assertions import AssertionCatalog
from katra.claims import (
    AnalysisMarks,
    Claim,
    FrameworkName,
    RuledClaim,
    Ruling,
    UnreconciledRuling,
)
from katra.critic import (
    CriticOutputError,
    ReviewProblems,
    assemble_claims,
    critic_view,
    merge_retry,
    problem_messages,
    review_issues,
)
from katra.frameworks import (
    PACKAGES,
    FrameworkSchemas,
    schemas_for,
)
from katra.markdown_loader import MarkdownLoader
from katra.node_requests import node_instruction, node_request
from katra.prompts import compose_critic_prompt, compose_recritic_prompt
from katra.skills import compose_critic_skills
from katra.sources import render_fenced
from katra.system_model import SystemModel

if TYPE_CHECKING:
    from katra.graph import FrameworkNodes

# The per-framework artifacts a review prompt reads, as ``{placeholder}`` in
# ``critic.md`` and ``recritic.md`` against the state-key artifact it resolves
# to. N critics run in parallel against one session state, which cannot hold N
# values for one key, so ``{drafts}`` is substituted at build time into
# ``{draft_view_stride}`` and each critic reads only its own framework's.
REVIEW_ARTIFACTS: Mapping[str, str] = MappingProxyType(
    {
        "drafts": "draft_view",
        "previous_review": "previous_review",
        "critic_issues": "critic_issues",
        "draft_roster": "draft_roster",
        "unreconciled_drafts": "unreconciled_drafts",
    }
)


#: The most batches of one framework's critic pass (#2804). The token
#: reservation of a job counts this many critic calls and this many re-ask
#: calls for each framework (:func:`~katra.budgets.llm_calls_for`), so a job
#: with more drafts fails before its critic runs (:class:`CriticBatchLimit`).
MAX_CRITIC_BATCHES = 20


class CriticBatchLimit(RuntimeError):
    """One framework drafted more than its critic rules on in
    :data:`MAX_CRITIC_BATCHES` batches.

    It names the framework, the critic node and the draft count, so the job
    stores a typed failure. It holds no text of a model.
    """

    def __init__(self, framework: FrameworkName, node: str, draft_count: int) -> None:
        super().__init__(
            f"{framework} drafted {draft_count} drafts, more than its critic rules"
            f" on in {MAX_CRITIC_BATCHES} batches"
        )
        self.framework = framework
        self.node = node
        self.draft_count = draft_count


def claims_of(payload: object) -> list[Any]:
    """The list inside an LLM node's emission, or empty if the node never ran.

    Lane agents and review nodes emit ``{"claims": [...]}`` rather than a bare
    array, because a bare ``list[...]`` schema is one ADK cannot convert into a
    response format — it sends none and the node generates unconstrained. The
    wrapper is the schema's shape, not the domain's, so it is unwrapped here at
    the boundary and nothing downstream carries it. The field name is neutral
    because the prompt asking for it is shared; see
    :class:`~katra.claims.ProposalBatch`.

    A missing key is a node that produced nothing, which is the same absence the
    bare-list read treated as empty; a *malformed* payload is not this
    function's to catch, since every element is validated by the caller.

    ``None`` reaches here from a node that ran and emitted no text at all — see
    :func:`~katra.graph.route_review`. It is not a dict, so it reads as the empty list, which
    is what makes "the critic returned nothing" the maximally malformed output
    rather than a special case.
    """
    if not isinstance(payload, dict):
        return []
    claims = payload.get("claims")
    return claims if isinstance(claims, list) else []


def rulings_of(ruled: Sequence[Any], schemas: FrameworkSchemas) -> list[Ruling]:
    """One critic's emission, revalidated as this framework's own ruling type.

    The one reader of "what shape is a critic's answer". The graph is not its
    only caller: ``evals/critic_review`` and ``evals/harness/critic_replay.py``
    replay a critic outside the graph, and ``evals/harness/follow_up_policies.py``
    reads an archived critic sample, and each has to parse it the same way.
    Parsing with the neutral :class:`~katra.claims.Ruling` instead
    refuses every STRIDE ruling, because ``frameworks/stride/critic.md`` asks
    for a ``confidence`` the neutral model forbids.
    """
    return list(schemas.rulings.model_validate({"claims": list(ruled)}).claims)


#: The rendered artifacts the re-ask prompt reads, as ``REVIEW_ARTIFACTS``
#: names them.
ReaskArtifact = Literal[
    "previous_review", "critic_issues", "draft_roster", "unreconciled_drafts"
]


@dataclass(frozen=True)
class Accepted:
    """One critic pass that reconciled with its drafts, assembled."""

    #: The actionable claims, ordered as the block carries them.
    claims: list[RuledClaim]
    #: The rejected claims, in the block's audit array.
    rejected: list[RuledClaim]
    #: What code dropped without a re-ask, for the report to record.
    settled: list[UnreconciledRuling] = field(default_factory=list)

    @property
    def count(self) -> int:
        """How many rulings the pass returned, for the routing event."""
        return len(self.claims) + len(self.rejected)


@dataclass(frozen=True)
class FirstPass:
    """What the second look merges the re-ask onto.

    ``rulings`` is the first pass in the ruling model's own spelling, which is
    what :func:`~katra.critic.merge_retry` compares: a provider may
    spell one ruling two ways across two calls, an optional key present as
    ``null`` in one and absent in the other, and a comparison over the raw
    payloads would read that as a change. ``repairable`` is every drafted ID a
    problem named, sorted: the whole of what the re-ask may change.
    """

    rulings: list[dict]
    repairable: list[str]


@dataclass(frozen=True)
class Unreconciled:
    """One ruling set that did not reconcile with its drafts."""

    #: One :class:`~katra.claims.UnreconciledRuling` per problem:
    #: the claim, which check found it, and the sentence the re-ask is asked to
    #: fix it by.
    problems: list[UnreconciledRuling]
    #: What code dropped without a re-ask, for the report to record. No re-ask
    #: reads it.
    settled: list[UnreconciledRuling] = field(default_factory=list, kw_only=True)

    @property
    def messages(self) -> list[str]:
        """Each problem's sentence, in the words the re-ask reads."""
        return problem_messages(self.problems)

    @property
    def revise_output(self) -> dict[str, int]:
        """What the router outputs on the ``revise`` edge: the re-ask's user turn."""
        return {"issue_count": len(self.problems)}


@dataclass(frozen=True)
class Reask(Unreconciled):
    """One first pass that did not reconcile, and everything the re-ask needs.

    Built in one place so the prompt and the check cannot disagree about which
    claims are in trouble: the messages say what did not reconcile and the view
    carries the drafts those messages name, and both come out of one call over
    one set.
    """

    #: Every drafted ID: the covering set the re-ask must reproduce.
    roster: list[str]
    #: The few drafts a structural fix cannot be made without reading.
    unreconciled: list[dict]
    #: The first pass, for the second look to merge the re-ask onto.
    first: FirstPass
    #: The first pass as the critic emitted it. The re-ask reconciles with
    #: the bytes the critic returned, not with a recomputed set.
    emitted: list[Any]

    @property
    def rendered_artifacts(self) -> dict[ReaskArtifact, str]:
        """Each rendered artifact the re-ask prompt reads, by artifact name."""
        return {
            "previous_review": render_fenced(self.emitted),
            "critic_issues": render_fenced(self.messages),
            "draft_roster": render_fenced(self.roster),
            "unreconciled_drafts": render_fenced(self.unreconciled),
        }

    def within(self, ids: Collection[str]) -> Reask:
        """This re-ask cut to the drafts ``ids`` names, for the call of one batch.

        Each check reads a ruling against its own draft, so a problem, a ruling
        and a draft each belong to the batch that holds their draft ID. A
        ruling on an ID that no lane drafted belongs to no batch, so each part
        shows it as the critic returned it. A part with no problems needs no
        call.
        """
        return Reask(
            problems=[problem for problem in self.problems if problem.claim_id in ids],
            settled=[mark for mark in self.settled if mark.claim_id in ids],
            roster=[claim_id for claim_id in self.roster if claim_id in ids],
            unreconciled=[view for view in self.unreconciled if view["id"] in ids],
            first=FirstPass(
                rulings=[r for r in self.first.rulings if r["id"] in ids],
                repairable=[i for i in self.first.repairable if i in ids],
            ),
            emitted=[
                ruling
                for ruling in self.emitted
                if ruling["id"] in ids or ruling["id"] not in self.roster
            ],
        )


@dataclass(frozen=True)
class Failed(Unreconciled):
    """One ruling set that does not reconcile and gets no further re-ask."""

    @property
    def error(self) -> CriticOutputError:
        """The one spelling of the failure a job reports, every problem at once."""
        return CriticOutputError("; ".join(self.messages))


@dataclass(frozen=True)
class CriticRound:
    """One framework's Critic round over what its Fan-In produced.

    The marks and the catalog travel together and neither has a default. A view built from fewer marks than the first pass read is a
    second reader of one draft (#1082): a critic told once that a quote was
    invented must not read the same quote clean on the second look, and a
    replay must send what the graph sent. ``quotes_checked`` is
    :attr:`~katra.fan_in.FanIn.quotes_checked`: where it is false,
    no quote carries a mark because no check read one. ``ruled_in`` is each
    unit the package's rule applies, which the check holds the rulings to.
    """

    framework: FrameworkName
    schemas: FrameworkSchemas
    model: SystemModel
    drafts: Sequence[Claim]
    marks: AnalysisMarks
    quotes_checked: bool
    assertions: AssertionCatalog | None
    ruled_in: frozenset[str]

    @classmethod
    def of(
        cls,
        framework: FrameworkName,
        model: SystemModel,
        drafts: Sequence[Claim],
        marks: AnalysisMarks,
        assertions: AssertionCatalog | None,
        *,
        quotes_checked: bool,
        ruled_in: Collection[str],
    ) -> CriticRound:
        """The round for one framework, with that framework's own schemas."""
        return cls(
            framework,
            schemas_for(framework),
            model,
            drafts,
            marks,
            quotes_checked,
            assertions,
            frozenset(ruled_in),
        )

    def view(self, only: Collection[str] | None = None) -> list[dict]:
        """The drafts the Critic reads, every computed fact already on them.

        ``only`` narrows the set to the drafts the re-ask must read; the marks
        and the catalog are the same on both passes by construction.
        """
        return critic_view(
            self.drafts,
            only=only,
            repaired=self.marks.repaired_quotes,
            unverified=self.marks.unverified_grounds,
            assertions=self.assertions,
            model=self.model,
        )

    def batches(self) -> list[CriticRound]:
        """This round cut into batches of its package's
        :attr:`~katra.frameworks.FrameworkPackage.critic_batch_size`, in draft
        order, for one critic call each.

        Each batch keeps the marks, the catalog and the model of the round, so
        a call reads its drafts with every computed fact on them. No drafts
        make no batch, and so no call.
        """
        drafts = list(self.drafts)
        size = PACKAGES[self.framework].critic_batch_size
        return [
            replace(self, drafts=drafts[start : start + size])
            for start in range(0, len(drafts), size)
        ]

    def check_batch_limit(self, node: str) -> None:
        """Raise :class:`CriticBatchLimit` where this round needs more than
        :data:`MAX_CRITIC_BATCHES` batches; ``node`` is the critic node."""
        if len(self.batches()) > MAX_CRITIC_BATCHES:
            raise CriticBatchLimit(self.framework, node, len(self.drafts))

    def joined(
        self, answers: Sequence[Sequence[Any]]
    ) -> tuple[list[Any], list[UnreconciledRuling]]:
        """The answers of :meth:`batches`, one ruling set in draft order.

        ``answers`` holds one emission for each batch, in batch order. A ruling
        on a draft of another batch rules on a draft that its call did not read,
        so code drops it and marks it ``invented``. A ruling on an ID that no
        batch holds stays, for :func:`~katra.critic.settle_in_code` to drop.
        """
        batches = self.batches()
        if len(answers) != len(batches):
            raise ValueError(
                f"{len(answers)} critic answers for {len(batches)} batches"
            )
        drafted = {draft.id for draft in self.drafts}
        rulings: list[Any] = []
        strays: list[UnreconciledRuling] = []
        for batch, answer in zip(batches, answers, strict=True):
            own = {draft.id for draft in batch.drafts}
            for ruling in answer:
                claim_id = ruling["id"]
                if claim_id in drafted and claim_id not in own:
                    strays.append(
                        UnreconciledRuling.of(
                            claim_id=claim_id,
                            kind="invented",
                            message=(
                                f"critic returned claim {claim_id!r}, which another"
                                " batch holds; code dropped the ruling"
                            ),
                        )
                    )
                else:
                    rulings.append(ruling)
        return rulings, strays

    def joined_replies(
        self, replies: Mapping[int, Sequence[Any]]
    ) -> tuple[list[Any], list[UnreconciledRuling]]:
        """:meth:`joined` over the replies of some batches, by batch index.

        A batch with no reply answers nothing, as a batch the re-ask did not
        call.
        """
        return self.joined(
            [replies.get(index, []) for index in range(len(self.batches()))]
        )

    def joined_rulings(self, answers: Sequence[Sequence[Ruling]]) -> list[Ruling]:
        """:meth:`joined` over parsed answers, as this framework's rulings.

        A replay parses each batch's answer and joins them as the graph does.
        """
        joined, _ = self.joined(
            [
                [ruling.model_dump(mode="json") for ruling in answer]
                for answer in answers
            ]
        )
        return self.rulings(joined)

    def summary(self) -> dict[str, Any]:
        """What the ``merge`` node outputs, and so the user turn its critic receives.

        ADK hands a node's output to the next node through ``to_user_content``,
        so this dictionary is the critic's user turn. The node returns it, and
        :func:`critic_request` builds the turn from it.

        ``unverified_count`` is ``None`` where no quote check ran, so a count
        over quotes that no check read never reads as zero. Each count holds
        only the marks on this round's drafts, so a batch counts its own.
        """
        ids = {draft.id for draft in self.drafts}
        unverified = [m for m in self.marks.unverified_grounds if m.claim_id in ids]
        mentions = [m for m in self.marks.unresolved_mentions if m.claim_id in ids]
        return {
            "framework": self.framework,
            "draft_count": len(self.drafts),
            "unverified_count": len(unverified) if self.quotes_checked else None,
            "unresolved_mention_count": len(mentions),
        }

    def rulings(self, emitted: Sequence[Any]) -> list[Ruling]:
        """A critic's emission as this framework's rulings."""
        return rulings_of(emitted, self.schemas)

    def canonical(self, emitted: Sequence[Any]) -> list[dict]:
        """The same emission in the ruling model's own spelling, one per ruling."""
        return [ruling.model_dump(mode="json") for ruling in self.rulings(emitted)]

    def first(self, emitted: Sequence[Any]) -> Accepted | Reask:
        """Rule on the first pass: the claims, or what the re-ask must read.

        The re-ask sees a roster of IDs plus the few it must read, not the
        whole set again. Its job is structural: cover exactly the drafted IDs,
        once each, with unknowns that resolve, and an ID carries the whole of
        that claim.
        """
        rulings, problems = self._rulings_and_problems(emitted)
        if not problems:
            return self._assembled(rulings, problems)
        return Reask(
            problems=list(problems.problems),
            settled=list(problems.settled),
            roster=[draft.id for draft in self.drafts],
            unreconciled=self.view(only=problems.implicated),
            first=FirstPass(
                rulings=[ruling.model_dump(mode="json") for ruling in rulings],
                repairable=sorted(problems.repairable),
            ),
            emitted=list(emitted),
        )

    def merge(
        self, first: FirstPass, emitted: Sequence[Any]
    ) -> tuple[list[Mapping[str, Any]], list[UnreconciledRuling]]:
        """The re-ask merged onto the first pass, and the changes it was not asked for.

        The re-ask's ruling applies only to the IDs a problem named; every
        other draft keeps the first pass's ruling, and a re-ask ruling that
        differs from it is recorded as drift and discarded
        (:func:`~katra.critic.merge_retry`). The merged set is what
        ``reviewed`` holds from here on, so :meth:`outcome` reads it next.
        """
        return merge_retry(
            first.rulings,
            self.canonical(emitted),
            first.repairable,
            [draft.id for draft in self.drafts],
        )

    def outcome(self, emitted: Sequence[Any]) -> Accepted | Failed:
        """The round's end over one ruling set: the claims, or what still fails.

        The second look, ``critic_failed`` and ``assemble`` all read a ruling
        set that gets no further re-ask, so they share this one answer.
        """
        rulings, problems = self._rulings_and_problems(emitted)
        if problems:
            return Failed(
                problems=list(problems.problems), settled=list(problems.settled)
            )
        return self._assembled(rulings, problems)

    def _rulings_and_problems(
        self, emitted: Sequence[Any]
    ) -> tuple[list[Ruling], ReviewProblems]:
        rulings = self.rulings(emitted)
        return rulings, review_issues(
            self.drafts, rulings, self.model, ruled_in=self.ruled_in
        )

    def _assembled(
        self, rulings: Sequence[Ruling], checked: ReviewProblems
    ) -> Accepted:
        claims, rejected = assemble_claims(
            self.drafts,
            rulings,
            self.model,
            self.schemas,
            ruled_in=self.ruled_in,
        )
        return Accepted(claims=claims, rejected=rejected, settled=list(checked.settled))


def critic_instruction(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    nodes: FrameworkNodes,
) -> str:
    """One framework's critic instruction, as the graph builds its critic node."""
    return _review_instruction(
        package_loader,
        prompt_loader,
        nodes,
        compose_critic_prompt(prompt_loader),
    )


def recritic_instruction(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    nodes: FrameworkNodes,
) -> str:
    """One framework's re-ask instruction, as the graph builds its recritic node."""
    return _review_instruction(
        package_loader,
        prompt_loader,
        nodes,
        compose_recritic_prompt(prompt_loader),
    )


def _review_instruction(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    nodes: FrameworkNodes,
    prompt: str,
) -> str:
    """One framework's critic or re-ask instruction, with its keys resolved.

    Both share :func:`~katra.skills.compose_critic_skills` byte for
    byte, so the re-ask reads the same rubric, the same ``critic.md`` and the
    same lane digest the critic did, it may have to re-rule a draft it dropped,
    and the two share that cacheable prefix across jobs.

    The placeholders a review prompt carries are this framework's own state
    keys, substituted here because N critics run against one session state.
    The job-varying placeholders stay for ADK to template.
    """
    for placeholder, artifact in REVIEW_ARTIFACTS.items():
        prompt = prompt.replace(f"{{{placeholder}}}", f"{{{nodes.key(artifact)}}}")
    skills = compose_critic_skills(package_loader, nodes.package)
    return node_instruction(skills, prompt)


@dataclass(frozen=True)
class BatchRequest:
    """What one batch's call reads beyond the state that every call shares.

    ``rendered`` maps each rendered state key that the batch's instruction
    reads to the batch's own text. ``turn`` is the batch's user turn, as ADK
    hands a node the output of the node before it.
    """

    rendered: Mapping[str, str]
    turn: Any


def critic_requests(
    nodes: FrameworkNodes, critic_round: CriticRound
) -> list[BatchRequest]:
    """What each call of this framework's critic reads, one for each batch.

    The graph's critic node and each critic replay send these.
    """
    return [
        BatchRequest(
            {nodes.key("draft_view"): render_fenced(batch.view())}, batch.summary()
        )
        for batch in critic_round.batches()
    ]


def recritic_requests(
    nodes: FrameworkNodes, critic_round: CriticRound, reask: Reask
) -> dict[int, BatchRequest]:
    """What each call of this framework's re-ask reads, by batch index.

    ``reask`` is the round's first look. Each batch with a problem gets one
    call over its own part (:meth:`Reask.within`), and a batch with none gets
    no call. The graph's re-ask node and the re-ask replay send these.
    """
    parts = {
        index: reask.within({draft.id for draft in batch.drafts})
        for index, batch in enumerate(critic_round.batches())
    }
    return {
        index: BatchRequest(
            {
                nodes.key(artifact): text
                for artifact, text in part.rendered_artifacts.items()
            },
            part.revise_output,
        )
        for index, part in parts.items()
        if part.problems
    }


async def rendered_request(
    template: str, state: Mapping[str, Any], request: BatchRequest
) -> tuple[str, types.Content]:
    """The instruction and the user turn of one batch's call, over ``state``."""
    return await node_request(
        template, {**state, **request.rendered}, request.turn, None
    )


async def critic_request(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    nodes: FrameworkNodes,
    shared: Mapping[str, str],
    critic_round: CriticRound,
) -> list[tuple[str, types.Content]]:
    """The requests this framework's critic node sends over ``critic_round``,
    one for each batch.

    ``shared`` holds the job-wide rendered keys ``prepare`` wrote: the model,
    the crossings and the input text. Each draft view is rendered here from
    the round, so a replay cannot show the critic a view that the node does
    not send.
    """
    template = critic_instruction(package_loader, prompt_loader, nodes)
    return [
        await rendered_request(template, shared, request)
        for request in critic_requests(nodes, critic_round)
    ]


async def recritic_request(
    package_loader: MarkdownLoader,
    prompt_loader: MarkdownLoader,
    nodes: FrameworkNodes,
    shared: Mapping[str, str],
    critic_round: CriticRound,
    reask: Reask,
) -> dict[int, tuple[str, types.Content]]:
    """The requests this framework's recritic node sends over ``reask``, by
    batch index.

    ``shared`` holds the job-wide rendered keys, as for :func:`critic_request`.
    Each batch's re-ask keys are rendered here from its part of ``reask``, and
    its user turn is the part's ``revise`` output.
    """
    template = recritic_instruction(package_loader, prompt_loader, nodes)
    return {
        index: await rendered_request(template, shared, request)
        for index, request in recritic_requests(nodes, critic_round, reask).items()
    }
