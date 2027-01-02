"""Tests for the fan-in: one framework's lane batches merged into its critic's
drafts."""

import json
import time
from timeit import timeit
from unittest.mock import Mock

import pytest

from katra import analysis, critic, fan_in, graph_api
from katra.assertions import (
    ABSENT,
    Assertion,
    AssertionCatalog,
    Subject,
    assertion_id,
)
from katra.claims import (
    MAX_ABSENT_PER_PROPOSAL,
    MAX_CLAIMS_PER_BATCH,
    MAX_GROUNDS_PER_CLAIM,
    MENTION_MAX_CHARS,
    Ground,
    Mitigation,
    QuoteCandidate,
)
from katra.fan_in import (
    MAX_QUOTES_PER_JOIN,
    DraftJoinError,
    join_drafts,
    snap_drafts,
)
from katra.frameworks import PACKAGES, TEXT_PACKAGES, agent_writes_key, schemas_for
from katra.frameworks.requirement import RequirementProposal
from katra.frameworks.threat import MAX_SEQUENCE, DraftThreat
from katra.graph_api import RecordGraph
from katra.model_size import MAX_ELEMENTS
from katra.sources import CARRIED_EVIDENCE_KINDS, DEFAULT_DESCRIPTION_LABEL
from tests.factories import (
    CATALOG,
    REPORTING_JOB,
    SCRIPTED_FRAMEWORKS,
    sample_draft,
    sample_proposal,
    three_hop_model,
    valid_model,
)

STRIDE = PACKAGES["stride"]

#: The five model-facing shapes STRIDE's own nodes speak in. ``assemble_claims``
#: needs the ruled record to build; the package itself carries the draft.
SCHEMAS = schemas_for("stride")

LABEL = DEFAULT_DESCRIPTION_LABEL
# The job's one source, as the executor hands it to the fan-in.
SOURCES = {LABEL: "Customers log in to the web app, which stores orders."}
# A flow the sample model really derives as a boundary crossing.
CROSSING = "flow:entity:customer>process:web-app>login"


@pytest.fixture
def model():
    return valid_model()


def mitigation(summary="Set HttpOnly and Secure on cookies"):
    return Mitigation(summary=summary)


ELEMENT_IDS = frozenset(
    {
        "entity:customer",
        "process:web-app",
        "store:orders-db",
        "flow:process:a>process:b>x",
    }
)


class TestJoinDrafts:
    def test_merges_in_canonical_stride_order(self, model):
        merged = join_drafts(
            {
                "tampering": [sample_draft("T-01", "tampering")],
                "spoofing": [sample_draft("S-01")],
                "repudiation": [sample_draft("R-01", "repudiation")],
            },
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert [draft.id for draft in merged.drafts] == ["S-01", "T-01", "R-01"]

    def test_absent_categories_contribute_nothing(self, model):
        joined = join_drafts(
            {"spoofing": [sample_draft()]},
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.drafts == [sample_draft()]

    def test_empty_analysis_is_legal(self, model):
        assert (
            join_drafts(
                {}, STRIDE, RecordGraph.of_projected(model, None), sources={}
            ).drafts
            == []
        )

    def test_an_assertion_ground_resolves_against_the_catalog_the_job_held(self, model):
        """The same catalog ``prepare`` derived the table from, handed in rather
        than re-resolved, so what an agent selected from and what its choice
        resolves against are one set. Without it the ground names nothing."""
        row = Assertion(
            subject="principal:shoppers",
            predicate="mfa-requirement",
            value=ABSENT,
            basis="inferred",
            origin="assertion-pass",
            explanation="password login only",
        )
        held = AssertionCatalog(
            subjects=[
                Subject(id="principal:shoppers", type="principal", label="shoppers")
            ],
            entries=[row],
        )
        draft = sample_draft(
            grounds=[Ground(kind="assertion", assertion=assertion_id(row))]
        )

        joined = join_drafts(
            {"spoofing": [draft]},
            STRIDE,
            RecordGraph.of_projected(model, held),
            sources={},
        )
        assert joined.drafts == [draft]
        with pytest.raises(DraftJoinError, match="does not offer"):
            join_drafts(
                {"spoofing": [draft]},
                STRIDE,
                RecordGraph.of_projected(model, None),
                sources={},
            )

    def test_a_claim_naming_only_absent_elements_is_dropped_and_marked(self, model):
        """A finding about nothing is not a finding. It drops the claim, never
        the job, and the mark names what was cited."""
        drafts = {
            "spoofing": [sample_draft(affected_element_ids=["process:does-not-exist"])]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert joined.drafts == []
        (mark,) = joined.marks.dropped_claims
        assert mark.claim_id == "S-01"
        assert "process:does-not-exist" in mark.reason
        assert joined.marks.unresolved_references == []

    def test_a_claim_left_naming_only_trust_zones_is_dropped_and_marked(self, model):
        """A zone is no target (ADR 0097). A claim whose other references
        resolve to nothing is left on zones alone, and is dropped with the rule
        named rather than passed on to fold to an empty target set.

        The draft rests on its quote alone and its prose names no element, so
        the hop bound has nothing to bound by and the zone reaches this check.
        """
        draft = sample_draft(
            affected_element_ids=["boundary:internal-network", "process:ghost"]
        )
        drafts = {"spoofing": [draft.model_copy(update={"grounds": draft.grounds[:1]})]}

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert joined.drafts == []
        (mark,) = joined.marks.dropped_claims
        assert mark.claim_id == "S-01"
        assert "only trust zones" in mark.reason
        assert "boundary:internal-network" in mark.reason

    def test_an_absent_element_beside_a_real_one_costs_only_itself(self, model):
        """The rule every other citation has: the reference is dropped and
        marked, and the claim stands on the elements that resolved."""
        drafts = {
            "spoofing": [
                sample_draft(affected_element_ids=["process:web-app", "process:ghost"])
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert draft.affected_element_ids == ["process:web-app"]
        assert [
            (m.claim_id, m.element_id) for m in joined.marks.unresolved_references
        ] == [("S-01", "process:ghost")]
        assert joined.marks.dropped_claims == []

    def test_a_respelled_element_reference_resolves_and_is_canonicalized(self, model):
        """The fold runs before the check, and the report carries the job's ID."""
        drafts = {"spoofing": [sample_draft(affected_element_ids=["Process:Web-App"])]}
        [joined] = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        ).drafts
        assert joined.affected_element_ids == ["process:web-app"]

    def test_a_duplicate_id_keeps_the_first_draft_and_drops_the_rest(self, model):
        """Deterministic: the lane order is the package's own, so the same
        draft survives on every run."""
        drafts = {
            "spoofing": [
                sample_draft("S-01", title="first"),
                sample_draft("S-01", title="second"),
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert [draft.title for draft in joined.drafts] == ["first"]
        (mark,) = joined.marks.dropped_claims
        assert (mark.claim_id, mark.title) == ("S-01", "second")
        assert "repeats the ID" in mark.reason

    def _conditional(
        self,
        threat_id,
        title,
        element="store:orders-db",
        attribute="encryption_at_rest",
    ):
        """A draft an ``unknown`` ground makes conditional. The critic still reads
        it."""
        return sample_draft(
            threat_id,
            "information-disclosure",
            title=title,
            verb="read",
            affected_element_ids=[element],
            grounds=[
                Ground(
                    kind="unknown-attribute",
                    element_id=element,
                    attribute=attribute,
                )
            ],
        )

    def test_two_conditional_drafts_at_one_place_both_reach_the_critic(self, model):
        """The fan-in deletes neither, and the critic rules on each.

        **One question, one reader.** Whether a draft holds is the critic's
        judgement, and every draft reaches it — a conditional one included. A
        second reader here keyed on the lane, the verb and the
        endpoint-resolved place would answer first by deleting one of the
        pair, and every archived duplicate rejection dropped a different
        finding (QA-2026-10-03-02-E3).
        """
        pair = [self._conditional("D-01", "first"), self._conditional("D-02", "second")]

        joined = join_drafts(
            {"information-disclosure": pair},
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        assert [draft.title for draft in joined.drafts] == ["first", "second"]
        assert joined.marks.dropped_claims == []
        view = {
            row["id"]: row
            for row in critic.critic_view(
                joined.drafts,
                only=None,
                repaired=(),
                unverified=(),
                graph=RecordGraph.of_projected(valid_model(), None),
            )
        }
        assert set(view) == {"D-01", "D-02"}
        assert not any("same_action_as" in row for row in view.values())

    def test_two_conditional_drafts_at_two_places_both_survive(self, model):
        """The key is the action and the place, not the fact they are both open."""
        drafts = {
            "information-disclosure": [
                self._conditional("D-01", "the store"),
                self._conditional(
                    "D-02",
                    "the flow",
                    "flow:process:web-app>store:orders-db>store-order",
                    "encryption_in_transit",
                ),
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert len(joined.drafts) == 2
        assert joined.marks.dropped_claims == []

    def test_a_reviewable_draft_is_left_to_the_critic(self, model):
        """Code drops no duplicate at all, whatever a draft rests on.

        Every draft is shown, so its duplicates are the critic's to rule on —
        and rejecting one is a judgement about which description is better,
        which code has no business making.
        """
        drafts = {
            "information-disclosure": [
                sample_draft("D-01", "information-disclosure", title="first"),
                sample_draft("D-02", "information-disclosure", title="second"),
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert [draft.title for draft in joined.drafts] == ["first", "second"]
        assert joined.marks.dropped_claims == []

    def test_a_lane_and_its_drafts_cannot_disagree_about_the_category(self, model):
        """There is nothing left here to check, and that is the point.

        A draft's category is stamped from the lane by ``resolve_proposals``
        rather than written by the agent, so this seam would be comparing a
        value against the one it was copied from. Whether a threat *belongs* in
        its lane is a question about the finding's content, and it is the
        critic's second judgement step.
        """
        drafts = {"spoofing": [sample_draft("T-01", "tampering")]}

        assert (
            join_drafts(
                drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
            )
            .drafts[0]
            .category
            == "tampering"
        )


class TestGroundReferences:
    """Catalog membership at the fan-in, through the reader the report shares.

    Every failure here is fatal. There is no re-ask path for a category agent's
    drafts — ``repair`` is extraction-only and ``recritic`` is critic-only — so
    an unresolved reference kills the job. The rule is
    :func:`katra.evidence.graph_ground_issues`: a ground is one the
    catalog derived from this model holds, and the same reader runs over every
    report that loads.
    """

    def grounded(self, *grounds, threat_id="S-01"):
        return {"spoofing": [sample_draft(threat_id, grounds=list(grounds))]}

    def test_a_quote_naming_a_source_the_job_never_carried_is_unverified(self, model):
        """The label is the agent's, so a label naming nothing is a quote that
        cannot be found — marked, and groundless if it stood alone."""
        drafts = self.grounded(
            Ground(kind="quote", text="anything", source_label="Never submitted"),
            Ground(kind="derived-fact", flow_id=CROSSING),
        )

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (mark,) = joined.marks.unverified_grounds
        assert "not one of this job's sources" in mark.reason
        assert "Never submitted" in mark.reason
        assert len(joined.drafts) == 1

    def test_an_unknown_attribute_on_an_element_that_does_not_exist(self, model):
        drafts = self.grounded(
            Ground(
                kind="unknown-attribute",
                element_id="store:ghost",
                attribute="encryption_at_rest",
            )
        )
        with pytest.raises(DraftJoinError, match="not in the system model"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_an_attribute_the_element_type_does_not_have(self, model):
        """An ExternalEntity has no ``encryption_at_rest``; naming one is a guess."""
        drafts = self.grounded(
            Ground(
                kind="unknown-attribute",
                element_id="entity:customer",
                attribute="encryption_at_rest",
            )
        )
        with pytest.raises(DraftJoinError, match="does not have"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_a_pointer_spelled_attribute_resolves(self, model):
        """A field name arriving as ``/exposure`` is the field ``exposure``.

        The spelling is the provider's, not the prompt's, and refusing it here
        would kill the job — the drafts of every lane thrown away over a leading
        slash on a name whose element really does carry the field.
        """
        drafts = {
            "spoofing": [
                sample_draft(
                    "S-01",
                    affected_element_ids=["store:orders-db"],
                    grounds=[
                        Ground(
                            kind="unknown-attribute",
                            element_id="store:orders-db",
                            attribute="/encryption_at_rest",
                        )
                    ],
                )
            ]
        }
        assert join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        ).drafts

    def test_a_pointer_spelled_attribute_the_element_lacks_still_fails(self, model):
        drafts = self.grounded(
            Ground(
                kind="unknown-attribute",
                element_id="entity:customer",
                attribute="/encryption_at_rest",
            )
        )
        with pytest.raises(DraftJoinError, match="does not have"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_an_absent_attribute_on_an_element_that_does_not_exist(self, model):
        """The absent branch resolves through the same check as the unknown one
        — it names the same two fields — and says which branch failed."""
        drafts = self.grounded(
            Ground(
                kind="absent-attribute",
                element_id="store:ghost",
                attribute="encryption_at_rest",
            )
        )
        with pytest.raises(DraftJoinError, match="an absent attribute"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_an_unknown_ground_on_an_attribute_the_model_states_is_refused(self, model):
        """The catalog decided the branch, so the branch is checked against it.

        ``exposure`` on the web app reads ``internet-facing``: no catalog entry
        exists for it, and a ground claiming it is unknown contradicts the
        model. At the fan-in this cannot happen, because the service built the
        ground from the catalog; the same reader runs over a loaded report,
        where nothing built it.
        """
        drafts = self.grounded(
            Ground(
                kind="unknown-attribute",
                element_id="process:web-app",
                attribute="exposure",
            )
        )
        with pytest.raises(DraftJoinError, match="reads as stated"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_an_absent_ground_on_an_unknown_control_is_refused(self, model):
        """The two attribute branches share their fields and not their state."""
        drafts = self.grounded(
            Ground(
                kind="absent-attribute",
                element_id="store:orders-db",
                attribute="encryption_at_rest",
            )
        )
        with pytest.raises(DraftJoinError, match="reads as unverified"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_a_derived_fact_naming_a_flow_that_does_not_cross(self, model):
        drafts = self.grounded(
            Ground(kind="derived-fact", flow_id="flow:not-a:crossing")
        )
        with pytest.raises(DraftJoinError, match="not a decided boundary crossing"):
            join_drafts(drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES)

    def test_a_respelled_source_label_resolves_to_the_jobs_label(self, model):
        """A quote whose label differs only in case cites the caller's bytes."""
        drafts = self.grounded(
            Ground(
                kind="quote",
                text="log in to the web app",
                source_label=LABEL.upper(),
            )
        )
        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )
        assert joined.drafts[0].grounds[0].source_label == LABEL
        assert joined.marks.unverified_grounds == []

    def test_the_label_half_does_not_run_without_sources(self, model):
        """The gate's own escape: no set to check against is not a wrong citation."""
        drafts = self.grounded(
            Ground(kind="quote", text="anything", source_label="Never submitted")
        )
        assert join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        ).drafts


class TestUnresolvedMentions:
    """Marked, never fatal: the fan-in has no re-ask path to use on prose."""

    def drafted(self, description, threat_id="S-01"):
        return {"spoofing": [sample_draft(threat_id, description=description)]}

    def test_an_id_the_model_contains_is_not_marked(self, model):
        joined = join_drafts(
            self.drafted("An attacker reaches process:web-app."),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.marks.unresolved_mentions == []

    def test_an_id_the_model_lacks_is_marked_and_the_job_survives(self, model):
        joined = join_drafts(
            self.drafted("It pivots into process:ghost."),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        assert [(m.claim_id, m.mention) for m in joined.marks.unresolved_mentions] == [
            ("S-01", "process:ghost")
        ]
        assert len(joined.drafts) == 1

    def test_the_exemplar_systems_ids_are_what_this_really_catches(self, model):
        """analyze.md forbids citing its worked exemplar; nothing checked it."""
        joined = join_drafts(
            self.drafted(
                "The attacker posts to process:web-api and reaches store:accounts-db."
            ),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert [m.mention for m in joined.marks.unresolved_mentions] == [
            "process:web-api",
            "store:accounts-db",
        ]

    def test_a_respelled_id_resolves_rather_than_being_marked(self, model):
        joined = join_drafts(
            self.drafted("Reaches Process:Web-App first."),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.marks.unresolved_mentions == []

    def test_marks_are_per_mention_not_per_threat(self, model):
        joined = join_drafts(
            self.drafted("From process:ghost through store:phantom."),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert [m.mention for m in joined.marks.unresolved_mentions] == [
            "process:ghost",
            "store:phantom",
        ]


class TestMissingMitigations:
    """Empty is licensed for one reason, and the grounds say whether it holds."""

    def drafted(self, *, mitigations, grounds=None):
        fields = {"mitigations": mitigations}
        if grounds is not None:
            fields["grounds"] = grounds
        return {"spoofing": [sample_draft("S-01", **fields)]}

    def test_a_threat_carrying_a_countermeasure_is_not_marked(self, model):
        joined = join_drafts(
            self.drafted(mitigations=[mitigation()]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.marks.missing_mitigations == []

    def test_empty_with_no_unknown_behind_it_is_marked(self, model):
        joined = join_drafts(
            self.drafted(mitigations=[]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert [m.claim_id for m in joined.marks.missing_mitigations] == ["S-01"]

    def test_empty_on_a_threat_conditional_on_an_unknown_is_licensed(self, model):
        """The one case the prompt allows, recognized by the branch its trigger
        picks."""
        joined = join_drafts(
            self.drafted(
                mitigations=[],
                grounds=[
                    Ground(
                        kind="unknown-attribute",
                        element_id="store:orders-db",
                        attribute="encryption_at_rest",
                    )
                ],
            ),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.marks.missing_mitigations == []

    def test_the_mark_never_costs_the_finding(self, model):
        joined = join_drafts(
            self.drafted(mitigations=[]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert [draft.id for draft in joined.drafts] == ["S-01"]


class TestNumberingByPosition:
    """Code numbers a lane's drafts by their place in the batch (#2355)."""

    def test_two_drafts_an_agent_numbered_alike_both_reach_the_critic(self):
        first = sample_proposal("S-01", title="Forged session")
        second = sample_proposal("S-01", title="Replayed token")

        merged = fan_in.fan_in(
            batches(spoofing=[first, second]),
            STRIDE,
            RecordGraph.of_projected(valid_model(), None),
            SOURCES,
        )

        assert [draft.id for draft in merged.drafts] == ["S-01", "S-02"]
        assert merged.marks.dropped_claims == []

    def test_the_lane_schema_asks_for_no_number(self):
        assert "sequence" not in json.dumps(SCHEMAS.proposals.model_json_schema())

    def test_a_number_the_agent_wrote_anyway_is_replaced_by_its_place(self):
        batch = SCHEMAS.proposals.model_validate_json(
            json.dumps({"claims": [sample_proposal("S-07").model_dump(mode="json")]})
        )

        assert [proposal.sequence for proposal in batch.claims] == [1]

    def test_only_a_key_in_the_lane_schema_is_the_agents(self):
        assert {name: agent_writes_key(name) for name in sorted(TEXT_PACKAGES)} == {
            "asvs": True,
            "stride": False,
        }

    def test_a_draft_that_fails_its_schema_is_named_by_its_place(self):
        """The mark never takes the number the agent wrote, which code now gives
        to a kept draft."""
        rows = [
            sample_proposal("S-01").model_dump(mode="json"),
            {**sample_proposal("S-02").model_dump(mode="json"), "verb": "teleport"},
            sample_proposal("S-03", title="Third").model_dump(mode="json"),
        ]

        merged = fan_in.fan_in(
            {"spoofing": SCHEMAS.proposals.model_validate({"claims": rows})},
            STRIDE,
            RecordGraph.of_projected(valid_model(), None),
            SOURCES,
        )

        assert [draft.id for draft in merged.drafts] == ["S-01", "S-02"]
        [mark] = merged.marks.dropped_claims
        assert mark.claim_id == "stride:spoofing:proposal-1"

    def test_a_draft_past_the_lane_cap_is_dropped_and_named(self):
        rows = [
            sample_proposal("S-01", title=f"Threat {place}").model_dump(mode="json")
            for place in range(MAX_SEQUENCE + 1)
        ]
        failed = {**rows[0], "verb": "teleport"}

        batch = SCHEMAS.proposals.model_validate({"claims": [failed, *rows]})

        assert len(batch.claims) == MAX_SEQUENCE
        assert [entry.index for entry in batch.invalid] == [0, MAX_SEQUENCE + 1]
        past = batch.invalid[1]
        assert past.scalars["title"] == f"Threat {MAX_SEQUENCE}"
        assert str(MAX_SEQUENCE) in past.error

    def test_a_batch_read_back_keeps_its_numbers(self):
        rows = [sample_proposal("S-04").model_dump(mode="json")] * 3
        batch = SCHEMAS.proposals.model_validate({"claims": rows})

        again = SCHEMAS.proposals.model_validate(batch.model_dump())

        assert [proposal.sequence for proposal in again.claims] == [1, 2, 3]
        assert again.invalid == batch.invalid


class TestQuoteVerification:
    """Marked per entry, failed closed per threat."""

    def quoting(self, text, threat_id="S-01", extra=()):
        grounds = [Ground(kind="quote", text=text, source_label=LABEL), *extra]
        return {"spoofing": [sample_draft(threat_id, grounds=grounds)]}

    def test_a_verifying_quote_is_not_marked(self, model):
        joined = join_drafts(
            self.quoting("log in to the web app"),
            STRIDE,
            RecordGraph.of_projected(model, None),
            SOURCES,
        )
        assert joined.marks.unverified_grounds == []

    def test_an_unfindable_quote_beside_a_good_ground_is_marked_not_fatal(self, model):
        """One bad quote beside good ones is still a justified finding. The
        quote leaves the grounds, and its mark keeps it."""
        drafts = self.quoting(
            "a sentence the submitter never wrote",
            extra=[Ground(kind="derived-fact", flow_id=CROSSING)],
        )
        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (draft,) = joined.drafts
        assert [ground.kind for ground in draft.grounds] == ["derived-fact"]
        assert [
            (m.claim_id, m.text, m.source_label)
            for m in joined.marks.unverified_grounds
        ] == [("S-01", "a sentence the submitter never wrote", LABEL)]
        assert LABEL in joined.marks.unverified_grounds[0].reason

    def test_a_body_of_adversarial_quotes_stops_at_the_body_deadline(
        self, model, monkeypatch
    ):
        """Tested against the rung, not against its own expectation: each of
        these quotes alone runs to the per-scan deadline, so the body's cost is
        the count times that unless one deadline covers them all. Three of
        them under a half-second body bound must finish in about that, where
        the per-scan bound alone would let them run for three scans.
        """
        from katra import grounding

        monkeypatch.setattr(grounding, "MAX_REPAIR_SECONDS_PER_BODY", 0.5)
        quote = " ".join(["ab"] * 133)
        source = " ".join(["ba"] * 147)
        drafts = {
            "spoofing": [
                sample_draft(
                    f"S-0{i}",
                    grounds=[Ground(kind="quote", text=quote, source_label=LABEL)],
                )
                for i in range(1, 4)
            ]
        }
        results = []

        def join() -> None:
            results.append(
                join_drafts(
                    drafts,
                    STRIDE,
                    RecordGraph.of_projected(model, None),
                    {LABEL: source},
                )
            )

        # ``timeit`` stops the garbage collector, so no collection counts.
        assert timeit(join, timer=time.thread_time, number=1) < 1.5
        (joined,) = results
        assert len(joined.marks.dropped_claims) == 3

    @staticmethod
    def quoted(count):
        """Spoofing drafts that hold ``count`` quote grounds in all."""
        ground = Ground(kind="quote", text="log in to the web app", source_label=LABEL)
        full, rest = divmod(count, MAX_GROUNDS_PER_CLAIM)
        sizes = [MAX_GROUNDS_PER_CLAIM] * full + ([rest] if rest else [])
        return {
            "spoofing": [
                sample_draft(f"S-{at + 1:02d}", grounds=[ground] * size)
                for at, size in enumerate(sizes)
            ]
        }

    def test_a_join_checks_the_quotes_up_to_its_bound(self, model):
        joined = join_drafts(
            self.quoted(MAX_QUOTES_PER_JOIN),
            STRIDE,
            RecordGraph.of_projected(model, None),
            SOURCES,
        )

        assert sum(len(draft.grounds) for draft in joined.drafts) == MAX_QUOTES_PER_JOIN

    def test_a_join_over_its_quote_bound_is_refused_before_a_quote_is_checked(
        self, model, monkeypatch
    ):
        """Each quote is one search of its source, so the work of the check is
        the count of quotes times the source. The count is bounded here, and
        the source by ``max_source_bytes``."""
        checked = Mock(return_value=True)
        monkeypatch.setattr(fan_in, "verify_normalized", checked)

        with pytest.raises(DraftJoinError, match=str(MAX_QUOTES_PER_JOIN)):
            join_drafts(
                self.quoted(MAX_QUOTES_PER_JOIN + 1),
                STRIDE,
                RecordGraph.of_projected(model, None),
                SOURCES,
            )
        assert checked.call_count == 0

    def test_a_refused_quote_near_the_source_is_repaired_and_marked(self, model):
        """The ground carries the submitter's words, and the mark carries
        the agent's, so the substitution is on the record. A repaired quote
        verifies, so it is never also marked unverified, and a claim resting on
        it alone is not groundless."""
        drafts = self.quoting("Customers log in to the web app which stores orders")

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (draft,) = joined.drafts
        assert draft.grounds[0].text == SOURCES[LABEL]
        (mark,) = joined.marks.repaired_quotes
        assert (mark.claim_id, mark.index) == ("S-01", 0)
        assert mark.written == "Customers log in to the web app which stores orders"
        assert 0.9 <= mark.similarity <= 1.0
        assert mark.moved == []
        assert mark.scan_complete is True
        assert joined.marks.unverified_grounds == []
        assert joined.marks.dropped_claims == []

    def test_a_repair_that_flips_a_negation_is_refused(self, model):
        """A window that changes a negation states the opposite fact, so the
        quote is unverified and the claim keeps its other ground. A guard,
        not proof of meaning: it compares negation and number tokens only."""
        sources = {
            LABEL: "Customers log in to the web app, which does not store orders."
        }
        drafts = self.quoting(
            "Customers log in to the web app, which does store orders.",
            extra=[Ground(kind="derived-fact", flow_id=CROSSING)],
        )

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources
        )

        (draft,) = joined.drafts
        assert [ground.kind for ground in draft.grounds] == ["derived-fact"]
        assert joined.marks.repaired_quotes == []
        assert [(m.claim_id, m.text) for m in joined.marks.unverified_grounds] == [
            ("S-01", "Customers log in to the web app, which does store orders.")
        ]

    def test_a_repair_that_changes_a_number_is_refused(self, model):
        sources = {LABEL: "Customers log in to the web app, which keeps 30 days."}
        drafts = self.quoting(
            "Customers log in to the web app, which keeps 90 days.",
            extra=[Ground(kind="derived-fact", flow_id=CROSSING)],
        )

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources
        )

        assert joined.marks.repaired_quotes == []
        assert [m.text for m in joined.marks.unverified_grounds] == [
            "Customers log in to the web app, which keeps 90 days."
        ]

    def test_a_claim_whose_only_quote_flips_a_negation_is_dropped(self, model):
        """No ground verifies, so the claim drops, as any groundless claim does."""
        sources = {
            LABEL: "Customers log in to the web app, which does not store orders."
        }
        drafts = self.quoting(
            "Customers log in to the web app, which does store orders."
        )

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources
        )

        assert joined.drafts == []
        assert [mark.claim_id for mark in joined.marks.dropped_claims] == ["S-01"]

    def test_a_repair_that_moves_no_negation_or_number_still_passes(self, model):
        """The neighbour of the guard: case, spacing and a comma keep the repair."""
        drafts = self.quoting("customers  log in to the WEB app which stores orders")

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (mark,) = joined.marks.repaired_quotes
        assert mark.moved == []
        assert joined.marks.unverified_grounds == []

    def test_the_critic_is_shown_what_a_repair_moved(self, model):
        drafts = self.quoting("Customers log in to the web app which stores orders")
        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (view,) = critic.critic_view(
            joined.drafts,
            repaired=joined.marks.repaired_quotes,
            only=None,
            unverified=(),
            graph=RecordGraph.of_projected(valid_model(), None),
        )

        assert view["repaired_quotes"] == [
            {
                "index": 0,
                "written": "Customers log in to the web app which stores orders",
                "moved": [],
            }
        ]
        (plain,) = critic.critic_view(
            joined.drafts,
            only=None,
            repaired=(),
            unverified=(),
            graph=RecordGraph.of_projected(valid_model(), None),
        )
        assert "repaired_quotes" not in plain

    def test_the_critic_is_shown_which_quote_was_not_found(self, model):
        """The other half of the repair mark (#1082).

        A quote the ladder could not find leaves the draft's grounds, and the
        view carries the failure with the quote. Without it, a critic would
        read the argument with no sign that a quote it rested on was
        invented.
        """
        drafts = self.quoting(
            "The database accepts every forged administrator token.",
            extra=[Ground(kind="derived-fact", flow_id=CROSSING)],
        )

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        (view,) = critic.critic_view(
            joined.drafts,
            unverified=joined.marks.unverified_grounds,
            only=None,
            repaired=(),
            graph=RecordGraph.of_projected(valid_model(), None),
        )
        assert [entry["text"] for entry in view["unverified_quotes"]] == [
            "The database accepts every forged administrator token."
        ]
        assert "forged" not in json.dumps(view["grounds"])
        assert LABEL in view["unverified_quotes"][0]["reason"]
        (plain,) = critic.critic_view(
            joined.drafts,
            only=None,
            repaired=(),
            unverified=(),
            graph=RecordGraph.of_projected(valid_model(), None),
        )
        assert "unverified_quotes" not in plain

    def test_a_claim_whose_every_ground_fails_is_dropped_and_marked(self, model):
        """The claim, not the job: one misquote on a claim that carries nothing
        else must not discard every other lane's work. The mark keeps the
        title and the quote the ladder could not find, because nothing else
        persists the draft and the next such drop would otherwise be a guess.
        """
        drafts = self.quoting("a sentence the submitter never wrote")
        drafts["tampering"] = [sample_draft("T-01", "tampering")]

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        assert [draft.id for draft in joined.drafts] == ["T-01"]
        (mark,) = joined.marks.dropped_claims
        assert mark.claim_id == "S-01"
        assert mark.title == drafts["spoofing"][0].title
        assert "a sentence the submitter never wrote" in mark.reason
        assert LABEL in mark.reason
        assert joined.marks.unverified_grounds == []

    def test_an_unresolvable_label_on_a_lone_quote_drops_the_claim(self, model):
        """A draft citing a source that does not exist and a draft quoting one
        that does wrongly are different faults, and the mark's reason tells
        them apart — but both leave the claim with nothing that verifies."""
        drafts = self.quoting("log in to the web app")
        drafts["spoofing"][0].grounds[0].source_label = "no-such-source"

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), SOURCES
        )

        assert joined.drafts == []
        (mark,) = joined.marks.dropped_claims
        assert "no-such-source" in mark.reason

    def test_the_text_check_does_not_run_without_sources(self, model):
        joined = join_drafts(
            self.quoting("never written anywhere"),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )
        assert joined.marks.unverified_grounds == []


class TestSnapDrafts:
    def test_affected_elements_arrive_in_the_jobs_spelling(self):
        draft = sample_draft(affected_element_ids=["Process:Web-App"])
        [snapped] = snap_drafts([draft], ELEMENT_IDS, ())
        assert snapped.affected_element_ids == ["process:web-app"]

    def test_an_unresolvable_reference_is_left_as_written(self):
        """The check that reports it can only name what the agent typed."""
        draft = sample_draft(affected_element_ids=["process:ghost"])
        [snapped] = snap_drafts([draft], ELEMENT_IDS, ())
        assert snapped.affected_element_ids == ["process:ghost"]

    @pytest.mark.parametrize(
        "ground, field, expected",
        [
            (
                Ground(
                    kind="unknown-attribute",
                    element_id="Process:Web-App",
                    attribute="exposure",
                ),
                "element_id",
                "process:web-app",
            ),
            (
                Ground(
                    kind="absent-attribute",
                    element_id="Process:Web-App",
                    attribute="exposure",
                ),
                "element_id",
                "process:web-app",
            ),
            (
                Ground(kind="derived-fact", flow_id="Flow:Process:A>Process:B>X"),
                "flow_id",
                "flow:process:a>process:b>x",
            ),
        ],
    )
    def test_each_ground_branch_snaps_its_own_reference(self, ground, field, expected):
        draft = sample_draft(grounds=[ground])
        [snapped] = snap_drafts([draft], ELEMENT_IDS, ())
        assert getattr(snapped.grounds[0], field) == expected

    def test_a_quote_label_snaps_to_the_jobs_label(self):
        draft = sample_draft(
            grounds=[
                Ground(
                    kind="quote", text="anything", source_label="system  DESCRIPTION"
                )
            ]
        )
        [snapped] = snap_drafts([draft], ELEMENT_IDS, {"System description"})
        assert snapped.grounds[0].source_label == "System description"

    def test_without_labels_a_quote_is_untouched(self):
        """A caller with no job passes no sources, so there is nothing to snap."""
        draft = sample_draft(
            grounds=[Ground(kind="quote", text="anything", source_label="Whatever")]
        )
        [snapped] = snap_drafts([draft], ELEMENT_IDS, ())
        assert snapped.grounds[0].source_label == "Whatever"

    def test_nothing_but_references_changes(self):
        draft = sample_draft(affected_element_ids=["Process:Web-App"])
        [snapped] = snap_drafts([draft], ELEMENT_IDS, ())
        assert snapped.model_dump(exclude={"affected_element_ids"}) == draft.model_dump(
            exclude={"affected_element_ids"}
        )


class TestAFreeStringFromAnAgentCannotOverrunAMark:
    """A mark's fields are bounded and the agent text they quote is not.

    Both writers below read a list or a description the model filled, so
    neither has a length of its own. A raise here lands in the merge node,
    where it fails the run and discards every lane that already answered.
    """

    def test_a_blank_element_id_is_skipped_rather_than_marked(self):
        model = valid_model()
        draft = sample_draft("S-01", affected_element_ids=["store:orders-db", ""])

        joined = join_drafts(
            {"spoofing": [draft]},
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        assert joined.marks.unresolved_references == []

    def test_a_long_mention_is_cut_to_the_marks_bound(self):
        model = valid_model()
        draft = sample_draft(
            "S-01",
            description=(
                "The threat reaches store:" + "a" * 400 + " and reads it there."
            ),
        )

        joined = join_drafts(
            {"spoofing": [draft]},
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        (mark,) = joined.marks.unresolved_mentions
        assert len(mark.mention) == MENTION_MAX_CHARS


class TestTheGroundsBoundTheCitedElements:
    """#441: ``affected_element_ids`` reaches two hops from the grounds' places."""

    @pytest.fixture
    def model(self):
        return three_hop_model()

    def test_the_reason_states_the_bound_the_check_reads(self):
        """``BEYOND_GROUNDS`` writes the bound in words, so it is held to
        ``BOUND_HOPS``, which ``within_bound`` reads."""
        from katra.claims import BEYOND_GROUNDS
        from katra.fan_in import BOUND_HOPS

        words = {1: "one", 2: "two", 3: "three"}
        assert BEYOND_GROUNDS.startswith(f"more than {words[BOUND_HOPS]} hops ")

    def test_an_element_three_hops_away_is_dropped_and_marked(self, model):
        from katra.claims import BEYOND_GROUNDS

        drafts = {
            "spoofing": [sample_draft(affected_element_ids=[CROSSING, REPORTING_JOB])]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert draft.affected_element_ids == [CROSSING]
        (mark,) = joined.marks.unresolved_references
        assert (mark.element_id, mark.reason) == (REPORTING_JOB, BEYOND_GROUNDS)

    def test_an_element_two_hops_away_is_kept(self, model):
        """The store a login leads to: where a threat grounded on the login lands."""
        drafts = {
            "spoofing": [
                sample_draft(affected_element_ids=[CROSSING, "store:orders-db"])
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert draft.affected_element_ids == [CROSSING, "store:orders-db"]
        assert joined.marks.unresolved_references == []

    def test_a_claim_on_quotes_alone_is_bounded_by_what_its_prose_cites(self, model):
        from katra.claims import BEYOND_GROUNDS

        drafts = {
            "spoofing": [
                sample_draft(
                    grounds=[
                        Ground(
                            kind="quote",
                            text="log in to the web app",
                            source_label=LABEL,
                        )
                    ],
                    description=f"A stolen cookie rides {CROSSING} as the customer.",
                    affected_element_ids=[CROSSING, "entity:customer"],
                )
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert draft.affected_element_ids == [CROSSING]
        (mark,) = joined.marks.unresolved_references
        assert (mark.element_id, mark.reason) == ("entity:customer", BEYOND_GROUNDS)

    def test_the_endpoints_of_a_cited_flow_are_in_reach(self, model):
        drafts = {
            "spoofing": [
                sample_draft(
                    affected_element_ids=[
                        CROSSING,
                        "entity:customer",
                        "process:web-app",
                    ]
                )
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert joined.marks.unresolved_references == []

    def test_a_claim_on_quotes_alone_is_bounded_by_its_own_prose(self, model):
        quote = Ground(
            kind="quote", text="Customers log in to the web app", source_label=LABEL
        )
        drafts = {
            "spoofing": [
                sample_draft(
                    grounds=[quote],
                    description="An attacker rides `entity:customer`'s session.",
                    affected_element_ids=["entity:customer", "store:orders-db"],
                )
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert draft.affected_element_ids == ["entity:customer"]

    def test_a_claim_whose_grounds_reach_none_of_its_elements_is_dropped(self, model):
        drafts = {"spoofing": [sample_draft(affected_element_ids=[REPORTING_JOB])]}

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        assert joined.drafts == []
        (dropped,) = joined.marks.dropped_claims
        assert "do not reach" in dropped.reason


class TestAGroundIsAboutTheClaimsElements:
    """#926: a claim may not rest on a fact about an unrelated element."""

    @pytest.fixture
    def model(self):
        return three_hop_model()

    def test_a_ground_about_none_of_the_elements_is_dropped_and_marked(self, model):
        """The claim is about the login; the reporting job is three hops off."""
        store = Ground(
            kind="unknown-attribute",
            element_id=REPORTING_JOB,
            attribute="exposure",
        )
        drafts = {
            "spoofing": [
                sample_draft(
                    grounds=[*sample_draft().grounds, store],
                    affected_element_ids=[CROSSING],
                )
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, None), sources={}
        )

        (draft,) = joined.drafts
        assert store not in draft.grounds
        (mark,) = joined.marks.unresolved_evidence
        assert mark.reference == f"out-of-scope:unknown:{REPORTING_JOB}:exposure"

    def test_an_assertion_ground_bounds_the_claims_elements(self, model):
        """The audit's reproduction: a fact about the login flow, attributed to
        the orders store. An assertion ground named no place, so nothing
        bounded the claim and it passed."""
        row = Assertion(
            subject=CROSSING,
            predicate="authentication-mechanism",
            value="a hardware token",
            basis="inferred",
            origin="assertion-pass",
            explanation="fixture",
        )
        catalog = AssertionCatalog(
            subjects=[Subject(id=CROSSING, type="interaction", label="login")],
            entries=[row],
        )
        drafts = {
            "spoofing": [
                sample_draft(
                    grounds=[Ground(kind="assertion", assertion=assertion_id(row))],
                    affected_element_ids=[REPORTING_JOB],
                )
            ]
        }

        joined = join_drafts(
            drafts, STRIDE, RecordGraph.of_projected(model, catalog), sources={}
        )

        assert joined.drafts == []
        (dropped,) = joined.marks.dropped_claims
        assert "do not reach" in dropped.reason


class TestASpentBodyDeadlineFoldsNoSource:
    """The bound the fan-in actually runs under.

    The fan-in prepares each source itself and calls ``faithful_repair``, so
    the guard that holds the bound is the one at the call site, and this is what
    holds it there.
    """

    def test_a_body_past_its_deadline_prepares_no_further_source(self, monkeypatch):
        def refuse(source: str):
            raise AssertionError("a source was folded past the body deadline")

        monkeypatch.setattr(fan_in, "prepare_source", refuse)
        monkeypatch.setattr(fan_in, "repair_deadline", lambda: time.thread_time() - 1)
        claims = [
            sample_draft(
                "S-01",
                grounds=[
                    Ground(
                        kind="quote",
                        text="a span this source does not contain at all",
                        source_label="description",
                    )
                ],
            )
        ]

        checked = fan_in._verify_quotes(claims, {"description": "Some other words."})

        assert checked.repaired == []
        assert [dropped.claim_id for dropped in checked.groundless] == ["S-01"]

    def test_a_body_with_time_left_still_repairs(self):
        """The guard refuses a spent body, never a live one."""
        source = "The ledger service talks to the accounts database."
        claims = [
            sample_draft(
                "S-01",
                grounds=[
                    Ground(
                        kind="quote",
                        text="The ledger service talks to the acounts database.",
                        source_label="description",
                    )
                ],
            )
        ]

        checked = fan_in._verify_quotes(claims, {"description": source})

        assert [repair.claim_id for repair in checked.repaired] == ["S-01"]


def batches(**proposals_by_lane):
    """Each lane against the batch its agent emitted, as the fan-in takes them."""
    return {
        lane: SCHEMAS.proposals.model_validate(
            {"claims": [proposal.model_dump(mode="json") for proposal in proposals]}
        )
        for lane, proposals in proposals_by_lane.items()
    }


class TestFanIn:
    """The one interface: batches in, drafts, marks, deferrals and coverage out."""

    @pytest.mark.parametrize("needs", ["code", ""])
    def test_each_deferred_proposal_is_named_by_its_claim_id(self, model, needs):
        """A unit holds the reason; the proposal that took it holds an ID, so a
        reader can tie a deferral back to what the lane emitted."""
        lane = "encoding-and-sanitization"
        proposal = RequirementProposal(
            title="t",
            description="d",
            requirement="2.4",
            needs_evidence=needs,
            direction="question" if needs else "gap",
            quotes=[QuoteCandidate(text="Shoppers sign in", source_label="note")],
        )
        stored = {lane: schemas_for("asvs").proposals(claims=[proposal])}

        merged = fan_in.fan_in(
            stored, PACKAGES["asvs"], RecordGraph.of_projected(model, None), sources={}
        )

        assert merged.deferred_ids == (["v5.0.0-1.2.4"] if needs else [])

    def test_the_fan_in_keeps_one_asvs_draft_for_each_requirement(self, model):
        """The ASVS rejection rate counts drafts with a verdict, and a draft is
        one requirement only while the fan-in keeps one draft for each ID
        (the maintainer's ruling of 2026-11-24 on #2307 N5). Two proposals
        for one requirement leave one draft."""
        lane = "encoding-and-sanitization"
        proposals = [
            RequirementProposal(
                title=title,
                description="d",
                requirement="2.4",
                needs_evidence="",
                direction="gap",
                quotes=[QuoteCandidate(text="Shoppers sign in", source_label="note")],
            )
            for title in ("first", "second")
        ]
        stored = {lane: schemas_for("asvs").proposals(claims=proposals)}

        merged = fan_in.fan_in(
            stored, PACKAGES["asvs"], RecordGraph.of_projected(model, None), sources={}
        )

        requirements = [CATALOG.requirement_of(draft.id) for draft in merged.drafts]
        assert requirements == ["V1.2.4"]

    def test_a_lane_with_no_batch_contributes_nothing(self, model):
        merged = fan_in.fan_in(
            batches(spoofing=[sample_proposal("S-01")]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        assert [draft.id for draft in merged.drafts] == ["S-01"]
        assert merged.drafts[0].category == "spoofing"
        assert merged.deferred == {}

    def test_a_proposal_resolves_to_the_draft_the_fixtures_promise(self, model):
        """The catalog is derived from the same model the agent chose from."""
        merged = fan_in.fan_in(
            batches(spoofing=[sample_proposal("S-01")]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        assert merged.drafts == [sample_draft("S-01")]

    def test_every_mark_is_narrowed_to_the_drafts_that_survived(self, model):
        """The #706 shape: a pass marks a draft that a later pass drops.

        The reference pass marks the invented element and keeps the draft on
        the real one; the bounds pass then finds the real one out of reach of
        the draft's grounds and drops the draft. The mark must go with it, and
        the drop must stay.
        """
        three_hops = REPORTING_JOB
        proposal = sample_proposal(
            "S-01", affected_element_ids=["process:invented", three_hops]
        )
        merged = fan_in.fan_in(
            batches(spoofing=[proposal]),
            STRIDE,
            RecordGraph.of_projected(three_hop_model(), None),
            SOURCES,
        )

        assert merged.drafts == []
        assert merged.marks.unresolved_references == []
        (dropped,) = merged.marks.dropped_claims
        assert dropped.claim_id == "S-01"

    def test_a_draft_on_a_ruled_out_unit_is_refused_with_the_reason(
        self, model, monkeypatch
    ):
        monkeypatch.setattr(
            DraftThreat, "unit_of", classmethod(lambda cls, draft: draft.id)
        )
        merged = fan_in.fan_in(
            batches(spoofing=[sample_proposal("S-01")]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            ruled_out={"S-01": "ruled out in code by a test"},
            sources={},
        )

        assert merged.drafts == []
        (dropped,) = merged.marks.dropped_claims
        assert (dropped.claim_id, dropped.reason) == (
            "S-01",
            "ruled out in code by a test",
        )

    def test_a_draft_that_rules_out_a_ruled_in_unit_is_refused(
        self, model, monkeypatch
    ):
        """A lane may not give a unit the rule says applies a second answer."""
        monkeypatch.setattr(
            DraftThreat, "unit_of", classmethod(lambda cls, draft: draft.id)
        )
        monkeypatch.setattr(
            DraftThreat, "excludes", classmethod(lambda cls, draft: True)
        )
        merged = fan_in.fan_in(
            batches(spoofing=[sample_proposal("S-01")]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            ruled_in={"S-01": "Applies: the rule says so."},
            sources={},
        )

        assert merged.drafts == []
        (dropped,) = merged.marks.dropped_claims
        assert dropped.reason.startswith("rules out a unit its framework's rule")

    def test_a_draft_that_rules_nothing_out_keeps_a_ruled_in_unit(self, model):
        merged = fan_in.fan_in(
            batches(spoofing=[sample_proposal("S-01")]),
            STRIDE,
            RecordGraph.of_projected(model, None),
            ruled_in={"S-01": "Applies: the rule says so."},
            sources={},
        )

        assert [draft.id for draft in merged.drafts] == ["S-01"]

    def test_coverage_is_accounted_per_lane_over_the_resolved_drafts(self, model):
        merged = fan_in.fan_in(
            batches(
                spoofing=[sample_proposal("S-01")],
                tampering=[sample_proposal("T-01", "tampering")],
            ),
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        )

        by_lane = {row.lane: row.drafts for row in merged.coverage}
        assert set(by_lane) == set(STRIDE.lanes)
        assert (by_lane["spoofing"], by_lane["tampering"]) == (1, 1)


class TestTheEmissionBound:
    """``MAX_CLAIMS_PER_BATCH``, carried here rather than by the model schema.

    A root-level array of objects carrying ``maxItems`` is a shape at least one
    vendor's structured output refuses outright, so the bound sits where code
    reads the output (#942). ``tests/test_framework_neutrality.py`` asks the same
    question of every registered package; these three drive the boundary.
    """

    def _batch(self, kept: int, malformed: int):
        rows = [
            sample_proposal(f"S-{number:02d}").model_dump(mode="json")
            for number in range(1, 4)
        ]
        return SCHEMAS.proposals.model_validate(
            {"claims": (rows * kept)[:kept] + [{"junk": 1}] * malformed}
        )

    def test_a_batch_at_the_cap_is_analyzed(self, model):
        batch = self._batch(MAX_CLAIMS_PER_BATCH, 0)

        assert len(batch.claims) == MAX_SEQUENCE
        assert len(batch.invalid) == MAX_CLAIMS_PER_BATCH - MAX_SEQUENCE
        assert fan_in.fan_in(
            {"spoofing": batch},
            STRIDE,
            RecordGraph.of_projected(model, None),
            sources={},
        ).drafts

    def test_a_batch_one_over_the_cap_is_refused_with_the_lane_and_the_count(
        self, model
    ):
        batch = self._batch(MAX_CLAIMS_PER_BATCH + 1, 0)

        with pytest.raises(
            fan_in.DraftJoinError,
            match=f"spoofing emitted {MAX_CLAIMS_PER_BATCH + 1}",
        ):
            fan_in.fan_in(
                {"spoofing": batch},
                STRIDE,
                RecordGraph.of_projected(model, None),
                sources={},
            )

    def test_the_bound_counts_what_the_agent_wrote_not_what_survived(self, model):
        """The case a bound on ``claims`` alone cannot see.

        The salvage validator files a malformed proposal under ``invalid``, so
        an emission that straddles the cap leaves neither list over it. Both
        halves are work: ``invalid_proposal_marks`` walks every entry of the
        malformed one.
        """
        half = MAX_CLAIMS_PER_BATCH // 2 + 1
        batch = self._batch(half, half)

        assert len(batch.claims) == MAX_SEQUENCE
        assert len(batch.invalid) == half * 2 - MAX_SEQUENCE
        with pytest.raises(fan_in.DraftJoinError, match=f"emitted {half * 2}"):
            fan_in.fan_in(
                {"spoofing": batch},
                STRIDE,
                RecordGraph.of_projected(model, None),
                sources={},
            )

    def test_a_lane_at_the_bound_reads_the_text_once_and_each_term_twice(
        self, monkeypatch
    ):
        """#1316: each absent term is one search of the model's joined text.

        One lane at its bound names 1,980 terms, and the fan-in searches each twice:
        3,960 searches. The resolver and the ground check read the text of the typed
        graph, and the graph reads it once. A search of each element value in turn makes
        one search for each of the 605 values of the model below, so the lane makes
        2,395,800 searches. A read of the text for each term in the resolver makes 1,982
        reads. Either holds one worker thread for seconds that no deadline can stop. The
        test counts the reads and the searches, because a time limit also measures the
        load on the machine.
        """
        model = valid_model()
        template = model.processes[0]
        model.processes += [
            template.model_copy(
                update={"id": f"process:worker-{index}", "name": f"Worker {index}"}
            )
            for index in range(MAX_ELEMENTS - len(model.elements()))
        ]
        proposals = [
            sample_proposal(
                f"S-{sequence:02d}",
                absent_elements=[
                    f"absent {sequence} {term}"
                    for term in range(MAX_ABSENT_PER_PROPOSAL)
                ],
            )
            for sequence in range(1, MAX_SEQUENCE + 1)
        ]
        reads = searches = 0
        read = graph_api.joined_text
        search = analysis.matches_term

        def counted_read(values):
            nonlocal reads
            reads += 1
            return read(values)

        def counted_search(term, text):
            nonlocal searches
            searches += 1
            return search(term, text)

        monkeypatch.setattr(graph_api, "joined_text", counted_read)
        monkeypatch.setattr(analysis, "matches_term", counted_search)

        merged = fan_in.fan_in(
            batches(spoofing=proposals),
            STRIDE,
            RecordGraph.of_projected(model, None),
            SOURCES,
        )

        assert reads == 1
        assert searches == 2 * MAX_SEQUENCE * MAX_ABSENT_PER_PROPOSAL
        assert len(merged.drafts) == MAX_SEQUENCE


@pytest.mark.parametrize("framework", sorted(TEXT_PACKAGES))
def test_each_package_keeps_the_proposal_objects_it_was_given(framework):
    """The fan-in names a deferred proposal by identity, so every package's
    split must hand back the objects it was given, never copies."""
    fixture = SCRIPTED_FRAMEWORKS[framework]
    proposals = (
        schemas_for(framework).proposals.model_validate_json(fixture.proposal).claims
    )

    kept, _ = PACKAGES[framework].record.partition_proposals(
        proposals, fixture.lane, CARRIED_EVIDENCE_KINDS, (), {}
    )

    assert kept
    assert all(any(held is given for given in proposals) for held in kept)


class TestTheReachOfOnePlace:
    """One hop of the bound, over the lookups of the typed graph."""

    def test_a_flow_reaches_its_two_endpoints(self):
        model = valid_model()
        flow = model.data_flows[0]

        assert fan_in._reach(RecordGraph.of_projected(model, None), [flow.id]) == (
            frozenset({flow.id, flow.source, flow.destination})
        )

    def test_an_element_reaches_the_flows_that_touch_it(self):
        """One hop from an element is the flows on it and the elements at their
        far ends, and never a second hop."""
        model = valid_model()
        place = model.data_flows[0].source

        reach = fan_in._reach(RecordGraph.of_projected(model, None), [place])

        touching = [
            other
            for other in model.data_flows
            if place in (other.source, other.destination)
        ]
        assert reach == frozenset(
            {place}
            | {other.id for other in touching}
            | {other.source for other in touching}
            | {other.destination for other in touching}
        )

    def test_a_place_the_model_does_not_hold_reaches_only_itself(self):
        graph = RecordGraph.of_projected(valid_model(), None)

        assert fan_in._reach(graph, ["process:nonexistent"]) == frozenset(
            {"process:nonexistent"}
        )

    def test_reach_is_the_union_over_the_places(self):
        """One call over two places answers what two calls answer together."""
        model = valid_model()
        graph = RecordGraph.of_projected(model, None)
        places = [element.id for element in model.zoned_elements()]

        assert fan_in._reach(graph, places) == frozenset().union(
            *(fan_in._reach(graph, [place]) for place in places)
        )
