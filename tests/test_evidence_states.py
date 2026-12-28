"""Evidence states carried from the fan-in to the assembled claim (#2270).

Each negative case sits beside a valid neighbour that differs in the one fact
the case is about, so a test that passes for the wrong reason fails its pair.
The repair that moves a negation or a number has its pair in
``tests/test_fan_in.py`` (#2297).
"""

from __future__ import annotations

import pytest

from katra.assertions import (
    ABSENT,
    UNCHECKED_BECAUSE,
    UNKNOWN,
    Qualifier,
    Subject,
    assertion_id,
    contradicted,
    contradictions,
    project,
    support_span,
    uncontradicted,
)
from katra.claims import Ground, ProposedVerdict, Ruling, UnknownRef, Verdict
from katra.critic import assemble_claims, critic_view
from katra.evidence import (
    absent_evidence_ref,
    evidence_catalog,
    graph_ground_issues,
    ground_gloss,
    lead_topics,
    prepared_view,
    render_catalog,
    unknown_evidence_ref,
)
from katra.fan_in import DraftJoinError, JoinedDrafts, join_drafts
from katra.frameworks import schemas_for
from katra.frameworks.stride import STRIDE
from katra.graph_api import RecordGraph
from katra.open_facts import reference_labels
from katra.sources import ANSWERS_LABEL
from katra.system_model import (
    DataStore,
    SystemModel,
    control_from_text,
    control_text,
)
from tests import test_assertions
from tests.factories import applied_projection, sample_draft, sample_ruling, valid_model
from tests.test_assertions import FLOW, stated
from tests.test_evidence import assertions, row
from tests.test_fan_in import CROSSING

SCHEMAS = schemas_for("stride")
ORDERS = "store:orders-db"
FIRST = "System description"
SECOND = "Payment notes"


def _with_encryption(value: str) -> SystemModel:
    """The sample model with the orders store's encryption at rest set to ``value``."""
    model = valid_model()
    store = model.get(ORDERS)
    assert isinstance(store, DataStore)
    store.encryption_at_rest = control_from_text(value)
    return model


def _join(grounds, sources=None, catalog=None, model=None):
    drafts = {"spoofing": [sample_draft("S-01", grounds=grounds)]}
    return join_drafts(
        drafts,
        STRIDE,
        RecordGraph.of_projected(model or valid_model(), catalog),
        sources or {},
    )


def _status(
    joined: JoinedDrafts, ruling: Ruling | None = None, model: SystemModel | None = None
) -> Verdict:
    assembled = assemble_claims(
        joined.drafts,
        [ruling or sample_ruling("S-01")],
        RecordGraph.of_projected(model or valid_model(), None),
        SCHEMAS,
        ruled_in=(),
    )
    claims = [*assembled.claims, *assembled.rejected_claims]
    assert len(claims) == 1
    return claims[0].verdict


#: Two sources that say different things.
SPLIT_SOURCES = {
    FIRST: "Customers log in to the web app, which stores orders.",
    SECOND: "Payments are settled by the card processor.",
}
#: Two sources that hold one sentence.
SAME_SOURCES = {
    FIRST: "The admin console has no login.",
    SECOND: "The admin console has no login.",
}


class TestTheSourceAQuoteNames:
    def test_a_quote_from_another_source_is_unverified(self):
        """Verbatim in the second source, labelled with the first: not found."""
        joined = _join(
            [
                Ground(
                    kind="quote",
                    text="Payments are settled by the card processor.",
                    source_label=FIRST,
                ),
                Ground(kind="derived-fact", flow_id=CROSSING),
            ],
            SPLIT_SOURCES,
        )

        assert [m.source_label for m in joined.marks.unverified_grounds] == [FIRST]
        assert joined.marks.repaired_quotes == []

    def test_the_same_quote_under_its_own_source_verifies(self):
        joined = _join(
            [
                Ground(
                    kind="quote",
                    text="Payments are settled by the card processor.",
                    source_label=SECOND,
                ),
                Ground(kind="derived-fact", flow_id=CROSSING),
            ],
            SPLIT_SOURCES,
        )

        assert joined.marks.unverified_grounds == []
        assert joined.drafts[0].grounds[0].source_label == SECOND

    def test_a_label_that_names_no_source_leaves_the_quote_unverified(self):
        """The text sits in a source, so only the label can refuse it."""
        joined = _join(
            [
                Ground(
                    kind="quote",
                    text="Payments are settled by the card processor.",
                    source_label="Meeting notes",
                ),
                Ground(kind="derived-fact", flow_id=CROSSING),
            ],
            SPLIT_SOURCES,
        )

        (mark,) = joined.marks.unverified_grounds
        assert mark.source_label == "Meeting notes"
        assert "not one of this job's sources" in mark.reason


class TestIdenticalTextInTwoSources:
    """One sentence in two sources: each quote keeps the source it names."""

    @pytest.mark.parametrize("label", [FIRST, SECOND])
    def test_the_quote_keeps_the_label_it_names(self, label):
        joined = _join(
            [
                Ground(
                    kind="quote",
                    text="The admin console has no login.",
                    source_label=label,
                ),
                Ground(kind="derived-fact", flow_id=CROSSING),
            ],
            SAME_SOURCES,
        )

        assert joined.marks.unverified_grounds == []
        assert joined.drafts[0].grounds[0].source_label == label


class TestAbsenceAgainstSilence:
    """A stated absence is a fact in hand; an unstated control is a question.

    That silence cannot be cited as an absence is held at the join by
    ``tests/test_fan_in.py`` (a ground naming an unknown as absent).
    """

    def test_a_claim_on_a_stated_absence_can_be_confirmed(self):
        model = _with_encryption("none")
        joined = _join(
            [
                Ground(
                    kind="absent-attribute",
                    element_id=ORDERS,
                    attribute="encryption_at_rest",
                )
            ],
            model=model,
        )

        assert _status(joined, model=model).status == "confirmed"

    def test_a_claim_on_silence_is_needs_info(self):
        model = _with_encryption("unknown")
        joined = _join(
            [
                Ground(
                    kind="unknown-attribute",
                    element_id=ORDERS,
                    attribute="encryption_at_rest",
                )
            ],
            model=model,
        )

        verdict = _status(joined, model=model)
        assert verdict.status == "needs-info"
        assert verdict.related_unknowns == [
            UnknownRef(element_id=ORDERS, attribute="encryption_at_rest")
        ]


class TestAConflictCarriedToTheClaim:
    """Two rows that disagree settle nothing, from the catalog to the verdict."""

    ABSENT_ROW = row()
    REQUIRED_ROW = row(value="required")

    def test_a_claim_on_a_disputed_row_is_needs_info(self):
        catalog = assertions(self.ABSENT_ROW, self.REQUIRED_ROW)
        ref = assertion_id(self.ABSENT_ROW)
        joined = _join(
            [Ground(kind="unknown-assertion", assertion=ref)], catalog=catalog
        )

        verdict = _status(joined)
        assert verdict.status == "needs-info"
        assert verdict.related_unknowns == [UnknownRef(assertion=ref)]

    def test_a_disputed_row_cannot_be_cited_as_settled(self):
        catalog = assertions(self.ABSENT_ROW, self.REQUIRED_ROW)

        with pytest.raises(DraftJoinError, match="leaves that row open"):
            _join(
                [Ground(kind="assertion", assertion=assertion_id(self.ABSENT_ROW))],
                catalog=catalog,
            )

    def test_the_settled_row_alone_can_be_confirmed(self):
        catalog = assertions(self.ABSENT_ROW)
        joined = _join(
            [Ground(kind="assertion", assertion=assertion_id(self.ABSENT_ROW))],
            catalog=catalog,
        )

        assert _status(joined).status == "confirmed"


class TestAConfirmationOnAnOpenFact:
    """An unresolved fact the argument needs never reads as confirmed."""

    GROUND = Ground(
        kind="unknown-attribute", element_id=ORDERS, attribute="encryption_at_rest"
    )

    def test_a_confirmation_that_dismisses_nothing_is_needs_info(self):
        assert _status(_join([self.GROUND])).status == "needs-info"

    def test_a_confirmation_that_names_the_fact_immaterial_stands(self):
        ruling = sample_ruling(
            "S-01",
            verdict=ProposedVerdict(
                immaterial_unknowns=[
                    UnknownRef(element_id=ORDERS, attribute="encryption_at_rest")
                ]
            ),
        )

        assert _status(_join([self.GROUND]), ruling).status == "confirmed"


class TestARowTheGraphContradicts:
    """A source row against an opposite graph value is an open question.

    Where a projection is not written into the graph, a row stating an absence
    beside an attribute stating a control is a contradiction the report names.
    The row is not a fact against that model, so the evidence catalog offers
    it as an open question, and a claim on it reads needs-info.
    """

    STORED = row(
        subject=ORDERS,
        predicate="storage-encryption",
        value=ABSENT,
        explanation="the description says the orders store is not encrypted",
    )

    STORE = Subject(id=ORDERS, type="component", label="orders database")

    def answer(self):
        """The stored absence, written as a submitter's answer."""
        return _as_answer(self.STORED, "Orders database: not encrypted.")

    def test_an_opposite_graph_value_is_named_and_the_row_is_open(self):
        model = _with_encryption("AES-256")
        catalog = assertions(self.STORED, subjects=(self.STORE,))

        assert [c.attribute for c in contradictions(catalog, model)] == [
            "encryption_at_rest"
        ]
        ground = evidence_catalog(model, catalog)[assertion_id(self.STORED)]
        assert ground.kind == "unknown-assertion"

    def test_a_claim_on_the_contradicted_row_is_needs_info(self):
        model = _with_encryption("AES-256")
        catalog = assertions(self.STORED, subjects=(self.STORE,))
        ref = assertion_id(self.STORED)
        joined = _join(
            [Ground(kind="unknown-assertion", assertion=ref)],
            catalog=catalog,
            model=model,
        )

        verdict = _status(joined, model=model)
        assert verdict.status == "needs-info"
        assert verdict.related_unknowns == [UnknownRef(assertion=ref)]

    def test_the_contradicted_row_cannot_be_cited_as_settled(self):
        model = _with_encryption("AES-256")
        catalog = assertions(self.STORED, subjects=(self.STORE,))

        with pytest.raises(DraftJoinError, match="leaves that row open"):
            _join(
                [Ground(kind="assertion", assertion=assertion_id(self.STORED))],
                catalog=catalog,
                model=model,
            )

    def test_an_answer_against_an_opposite_graph_value_stays_settled(self):
        """An answer settles the fact even against the sources (#1225), so the
        graph's opposite value does not hold an answered row open."""
        model = _with_encryption("AES-256")
        answer = self.answer()
        catalog = assertions(answer, subjects=(self.STORE,))

        assert [c.attribute for c in contradictions(catalog, model)] == [
            "encryption_at_rest"
        ]
        ground = evidence_catalog(model, catalog)[assertion_id(answer)]
        assert ground.kind == "assertion"

    def test_a_scoped_row_beside_an_answer_stays_settled(self):
        """The answer alone makes the projected value, so the scoped row the
        projection groups beside it is not what the graph contradicts."""
        model = _with_encryption("AES-256")
        answer = self.answer()
        backups = self.STORED.model_copy(
            update={
                "value": "AES-256",
                "scope": [Qualifier(kind="resource", value="backups")],
            }
        )
        catalog = assertions(answer, backups, subjects=(self.STORE,))

        assert contradicted(catalog, model) == ()
        ground = evidence_catalog(model, catalog)[assertion_id(backups)]
        assert ground.kind == "assertion"

    def test_an_agreeing_graph_value_carries_the_row_and_names_nothing(self):
        model = _with_encryption("none")
        catalog = assertions(self.STORED, subjects=(self.STORE,))

        offered = evidence_catalog(model, catalog)
        assert contradictions(catalog, model) == ()
        assert assertion_id(self.STORED) not in offered
        ref = absent_evidence_ref(ORDERS, "encryption_at_rest")
        assert offered[ref].kind == "absent-attribute"


def _as_answer(row, said, **update):
    """``row`` written as a submitter's answer that quotes ``said``."""
    return row.model_copy(
        update={
            "origin": "answer",
            "basis": "stated",
            "support": [support_span(said, ANSWERS_LABEL, said)],
            **update,
        }
    )


class TestARejectedAnswer:
    """An answer a reviewer set aside makes no projected value, so it neither
    exempts a contradiction nor lifts the guard on an unchecked row."""

    SAID = "Orders database: encrypted with AES-256."

    def answer(self, row, value):
        return _as_answer(row, self.SAID, value=value, assessment="unsupported")

    def test_the_source_row_it_sits_beside_is_still_held_open(self):
        source = TestARowTheGraphContradicts.STORED
        catalog = assertions(
            self.answer(source, "AES-256"),
            source,
            subjects=(TestARowTheGraphContradicts.STORE,),
        )
        model = _with_encryption("AES-256")

        assert contradicted(catalog, model) == (source,)
        ground = evidence_catalog(model, catalog)[assertion_id(source)]
        assert ground.kind == "unknown-assertion"

    def test_it_does_not_lift_the_unchecked_guard(self):
        source = stated()
        catalog = assertions(
            self.answer(source, "a hardware token"),
            source,
            subjects=(Subject(id=FLOW, type="interaction", label="place order"),),
        )
        graph = test_assertions.TestAGraphAttributeAndItsRowsStatingOpposites()
        model = graph.model("unknown")

        updated, _ = applied_projection(model, catalog)

        (flow,) = updated.data_flows
        assert control_text(flow.authentication).startswith("unknown")


def test_an_answer_of_unknown_does_not_lift_the_unchecked_guard():
    """An answer that the submitter does not know makes no value, so an
    unchecked row beside it still cannot close the lead (ADR 0041): the stated
    absence stays, and the row is the open question beside it."""
    source = stated()
    dunno = _as_answer(
        source,
        "Place order: no idea how it authenticates.",
        value=UNKNOWN,
        reason="hedged",
    )
    catalog = assertions(
        dunno,
        source,
        subjects=(Subject(id=FLOW, type="interaction", label="place order"),),
    )
    graph = test_assertions.TestAGraphAttributeAndItsRowsStatingOpposites()

    updated, _ = applied_projection(graph.model("none"), catalog)

    (flow,) = updated.data_flows
    assert control_text(flow.authentication) == "none"
    assert contradicted(catalog, updated) == (source,)


class TestTheGraphSideOfAContradiction:
    """A graph absence the rows contradict is no fact a lane may cite.

    The maintainer's ruling of 2026-11-18 on the #2302 open items: the
    evidence catalog drops the ``absent-attribute`` entry of a contradicted
    attribute, and the row's ``unknown-assertion`` entry carries the question.
    """

    ENCRYPTED = TestARowTheGraphContradicts.STORED.model_copy(
        update={"value": "AES-256"}
    )
    STORE = TestARowTheGraphContradicts.STORE
    ABSENT_REF = absent_evidence_ref(ORDERS, "encryption_at_rest")

    def test_the_contradicted_absence_is_not_offered(self):
        catalog = assertions(self.ENCRYPTED, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert offered[assertion_id(self.ENCRYPTED)].kind == "unknown-assertion"

    def test_an_absence_no_row_contradicts_is_still_offered(self):
        """The neighbour: rows about another store leave this absence alone."""
        offered = evidence_catalog(_with_encryption("none"), assertions())

        assert offered[self.ABSENT_REF].kind == "absent-attribute"

    def test_an_answer_the_graph_contradicts_drops_the_absence_too(self):
        """An answer settles the fact even against the sources (#1225), so the
        graph's opposite value is no fact either."""
        answer = _as_answer(self.ENCRYPTED, "Orders database: AES-256 at rest.")
        catalog = assertions(answer, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert offered[assertion_id(answer)].kind == "assertion"


class TestCompatibleRowsBesideAGraphAbsence:
    """Two rows that both hold, beside an extracted ``none``, in a normal job.

    The ``compatible`` projection leaves the attribute as extraction wrote it,
    so each row's own state is compared with the graph attribute (the
    maintainer's ruling of 2026-11-18).
    """

    CREDENTIAL = Subject(id="credential:api-key", type="credential", label="api key")
    FLOW_SUBJECT = Subject(id=FLOW, type="interaction", label="place order")

    def rows(self):
        return (
            stated(),
            stated(predicate="credential-presented", value="credential:api-key"),
        )

    def catalog(self):
        return assertions(*self.rows(), subjects=(self.FLOW_SUBJECT, self.CREDENTIAL))

    def model(self, authentication):
        graph = test_assertions.TestAGraphAttributeAndItsRowsStatingOpposites()
        return graph.model(authentication)

    def test_the_rows_are_open_against_an_extracted_none(self):
        catalog = self.catalog()
        model, applied = applied_projection(self.model("none"), catalog)
        offered = evidence_catalog(model, catalog)

        assert applied == ()
        assert [c.attribute for c in contradictions(catalog, model)] == [
            "authentication"
        ]
        assert contradicted(catalog, model) == self.rows()
        assert {offered[assertion_id(entry)].kind for entry in self.rows()} == {
            "unknown-assertion"
        }
        assert absent_evidence_ref(FLOW, "authentication") not in offered

    def test_the_rows_stay_settled_beside_a_stated_control(self):
        """The neighbour: the graph states a control, which the rows agree with."""
        catalog = self.catalog()
        model = self.model("session cookie")
        offered = evidence_catalog(model, catalog)

        assert contradictions(catalog, model) == ()
        assert {offered[assertion_id(entry)].kind for entry in self.rows()} == {
            "assertion"
        }


class TestADisputedPairUnderARefusedProjection:
    """Two rows that disagree over a field the gate left as extraction wrote it.

    An applied projection shows the field as a qualified unknown, which the
    attribute enumeration offers. Where the projection was not applied, the
    field states a value, so each row of the pair is offered as an open
    question (the maintainer's ruling of 2026-11-18).
    """

    STORE = TestARowTheGraphContradicts.STORE
    ABSENCE = TestARowTheGraphContradicts.STORED
    ENCRYPTED = ABSENCE.model_copy(update={"value": "AES-256", "explanation": "b"})

    def catalog(self):
        return assertions(self.ABSENCE, self.ENCRYPTED, subjects=(self.STORE,))

    def test_each_row_is_open_where_the_projection_was_not_applied(self):
        offered = evidence_catalog(_with_encryption("none"), self.catalog())

        assert offered[assertion_id(self.ABSENCE)].kind == "unknown-assertion"
        assert offered[assertion_id(self.ENCRYPTED)].kind == "unknown-assertion"

    def test_the_field_carries_the_question_where_the_projection_applied(self):
        """The neighbour: the qualified unknown is the question."""
        catalog = self.catalog()
        model, applied = applied_projection(_with_encryption("none"), catalog)
        offered = evidence_catalog(model, catalog)

        assert [projection.reason for projection in applied] == ["several-values"]
        assert assertion_id(self.ABSENCE) not in offered
        assert assertion_id(self.ENCRYPTED) not in offered
        store = model.get(ORDERS)
        assert isinstance(store, DataStore)
        assert control_text(store.encryption_at_rest).startswith(UNKNOWN)


class TestAContradictedRowIsOpen:
    """A row the projected graph contradicts is open, and it is no fact
    against the model (the maintainer's ruling of 2026-11-18).
    :func:`~katra.assertions.contradicted` holds the rule, and the evidence
    catalog and the typed graph read it."""

    STORE = TestARowTheGraphContradicts.STORE
    STORED = TestARowTheGraphContradicts.STORED

    def test_a_contradicted_row_is_open(self):
        catalog = assertions(self.STORED, subjects=(self.STORE,))

        model = _with_encryption("AES-256")

        assert contradicted(catalog, model) == (self.STORED,)
        assert uncontradicted(catalog, model) == ()

    def test_an_agreeing_row_is_not_contradicted(self):
        """The neighbour: the graph holds the absence the row states."""
        catalog = assertions(self.STORED, subjects=(self.STORE,))

        assert uncontradicted(catalog, _with_encryption("none")) == (self.STORED,)

    def test_an_answer_the_graph_contradicts_is_not_open(self):
        """An answer settles the fact even against the sources (#1225)."""
        answer = _as_answer(self.STORED, "Orders database: not encrypted.")
        catalog = assertions(answer, subjects=(self.STORE,))

        assert uncontradicted(catalog, _with_encryption("AES-256")) == (answer,)


def test_a_claim_on_a_contradicted_absence_is_told_why():
    """The ground check names the contradiction, not the field's state."""
    catalog = assertions(
        TestTheGraphSideOfAContradiction.ENCRYPTED,
        subjects=(TestARowTheGraphContradicts.STORE,),
    )
    ground = Ground(
        kind="absent-attribute", element_id=ORDERS, attribute="encryption_at_rest"
    )
    claim = sample_draft("S-01", grounds=[ground])

    (issue,) = graph_ground_issues(
        [claim], RecordGraph.of_projected(_with_encryption("none"), catalog)
    )
    assert "the assertion rows contradict" in issue


class TestRowsUnderARefusedProjection:
    """Which open rows a refused projection offers, and which shapes the
    per-row comparison reaches."""

    STORE = TestARowTheGraphContradicts.STORE
    ENCRYPTED = TestTheGraphSideOfAContradiction.ENCRYPTED

    def test_a_silent_row_beside_a_stated_row_is_not_offered(self):
        """A projection that writes settles the field from the stated row; a
        silent row beside it is no question, whether or not the model holds
        the value."""
        silent = self.ENCRYPTED.model_copy(
            update={"value": UNKNOWN, "reason": "silent", "explanation": "c"}
        )
        catalog = assertions(self.ENCRYPTED, silent, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("AES-128"), catalog)

        assert offered[assertion_id(self.ENCRYPTED)].kind == "assertion"
        assert assertion_id(silent) not in offered

    def test_two_values_in_one_state_contradict_an_opposite_field(self):
        """Two stated values that disagree with each other both state a
        control, so a graph absence beside them is contradicted."""
        other = self.ENCRYPTED.model_copy(
            update={"value": "AES-128", "explanation": "d"}
        )
        catalog = assertions(self.ENCRYPTED, other, subjects=(self.STORE,))
        model = _with_encryption("none")

        (found,) = contradictions(catalog, model)
        assert found.values == ("AES-256", "AES-128")
        offered = evidence_catalog(model, catalog)
        assert TestTheGraphSideOfAContradiction.ABSENT_REF not in offered
        assert offered[assertion_id(other)].kind == "unknown-assertion"

    def test_an_unscoped_row_beside_a_scoped_one_is_compared(self):
        """The scoped row states a narrower fact and is not compared; the
        unscoped absence states the opposite of the field."""
        absence = TestARowTheGraphContradicts.STORED
        backups = self.ENCRYPTED.model_copy(
            update={"scope": [Qualifier(kind="resource", value="backups")]}
        )
        catalog = assertions(absence, backups, subjects=(self.STORE,))
        model = _with_encryption("AES-256")

        assert contradicted(catalog, model) == (absence,)
        offered = evidence_catalog(model, catalog)
        assert offered[assertion_id(absence)].kind == "unknown-assertion"
        assert offered[assertion_id(backups)].kind == "assertion"


def test_an_unknown_ground_on_a_contradicted_field_is_told_its_state():
    """The contradiction message is for a cited absence; an unknown ground on
    a field that states a value is told the field's state."""
    catalog = assertions(
        TestARowTheGraphContradicts.STORED,
        subjects=(TestARowTheGraphContradicts.STORE,),
    )
    ground = Ground(
        kind="unknown-attribute", element_id=ORDERS, attribute="encryption_at_rest"
    )
    claim = sample_draft("S-01", grounds=[ground])

    (issue,) = graph_ground_issues(
        [claim], RecordGraph.of_projected(_with_encryption("AES-256"), catalog)
    )
    assert "reads as stated" in issue


def test_a_disputed_pair_beside_an_unknown_field_is_asked_once():
    """The field reads unknown, so the attribute enumeration carries the
    question, and the pair is not offered a second time."""
    absence = TestARowTheGraphContradicts.STORED
    encrypted = TestADisputedPairUnderARefusedProjection.ENCRYPTED
    catalog = assertions(
        absence, encrypted, subjects=(TestARowTheGraphContradicts.STORE,)
    )
    offered = evidence_catalog(_with_encryption(UNKNOWN), catalog)

    assert assertion_id(absence) not in offered
    assert assertion_id(encrypted) not in offered


def test_a_mechanism_written_none_is_a_stated_value():
    """Only the registry's absence states a missing control
    (``states_missing``); a free-text value that reads ``none`` is spelled
    as written and projects as stated."""
    written = stated(value="none")
    catalog = assertions(
        written, subjects=(Subject(id=FLOW, type="interaction", label="place order"),)
    )

    (projection,) = project(catalog)
    assert (projection.value, projection.reason) == ("none", "stated")


class TestAnAbsenceUnderAHiddenQualification:
    """A field under a qualifying projection the gate refused is offered as
    the applied projection would show it: an unknown (the maintainer's ruling
    of 2026-11-18 on #2270, and #2307 N1b). Its absence is no stated fact.
    Open rows under it are offered as questions too, and a settled row under
    it stays a fact."""

    STORE = TestARowTheGraphContradicts.STORE
    ABSENCE = TestARowTheGraphContradicts.STORED
    ENCRYPTED = TestADisputedPairUnderARefusedProjection.ENCRYPTED
    ABSENT_REF = TestTheGraphSideOfAContradiction.ABSENT_REF
    UNKNOWN_REF = unknown_evidence_ref(ORDERS, "encryption_at_rest")

    def test_a_disputed_pair_drops_the_absence(self):
        catalog = assertions(self.ABSENCE, self.ENCRYPTED, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert offered[self.UNKNOWN_REF].kind == "unknown-attribute"
        assert offered[assertion_id(self.ENCRYPTED)].kind == "unknown-assertion"

    def test_a_hedged_row_drops_the_absence(self):
        hedged = self.ABSENCE.model_copy(
            update={"value": UNKNOWN, "reason": "hedged", "explanation": "e"}
        )
        catalog = assertions(hedged, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert offered[self.UNKNOWN_REF].kind == "unknown-attribute"
        assert offered[assertion_id(hedged)].kind == "unknown-assertion"

    def test_a_silent_row_keeps_the_absence(self):
        """The neighbour: a silent row leaves the field as extraction wrote it."""
        silent = self.ABSENCE.model_copy(
            update={"value": UNKNOWN, "reason": "silent", "explanation": "f"}
        )
        catalog = assertions(silent, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert offered[self.ABSENT_REF].kind == "absent-attribute"
        assert self.UNKNOWN_REF not in offered

    def test_a_set_aside_row_offers_the_field_as_an_unknown(self):
        """A row a reviewer set aside qualifies the field too. No row carries
        a question, so the field does."""
        rejected = self.ENCRYPTED.model_copy(update={"assessment": "unsupported"})
        catalog = assertions(rejected, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert assertion_id(rejected) not in offered
        assert offered[self.UNKNOWN_REF].kind == "unknown-attribute"

    def test_a_scoped_row_stays_a_fact_beside_the_unknown_field(self):
        """A scoped row is a settled fact about part of the store; the field
        about the whole store is the question."""
        backups = self.ENCRYPTED.model_copy(
            update={"scope": [Qualifier(kind="resource", value="backups")]}
        )
        catalog = assertions(backups, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert self.ABSENT_REF not in offered
        assert offered[assertion_id(backups)].kind == "assertion"
        assert offered[self.UNKNOWN_REF].kind == "unknown-attribute"

    def test_a_field_that_states_a_control_is_offered_as_an_unknown(self):
        """The applied projection writes a qualified unknown over a stated
        control too."""
        hedged = self.ENCRYPTED.model_copy(
            update={"value": UNKNOWN, "reason": "hedged", "explanation": "h"}
        )
        catalog = assertions(hedged, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("AES-256"), catalog)

        assert offered[self.UNKNOWN_REF].kind == "unknown-attribute"

    def test_the_entry_names_the_value_the_field_states(self):
        """ "Never stated" would deny the model the lane reads beside it."""
        rejected = self.ENCRYPTED.model_copy(update={"assessment": "unsupported"})
        catalog = assertions(rejected, subjects=(self.STORE,))
        model = _with_encryption("none")

        rendered = render_catalog(
            evidence_catalog(model, catalog), RecordGraph.of_projected(model, catalog)
        )
        graph = RecordGraph.of_projected(model, catalog)
        label = reference_labels(graph)[self.UNKNOWN_REF]

        expected = "`encryption_at_rest` reads `none`, but the sources leave it open"
        assert f"| `{self.UNKNOWN_REF}` | {expected} |" in rendered
        assert label.endswith("encryption at rest, open, though the model reads none")

    def test_the_critic_reads_the_words_the_lane_read(self):
        rejected = self.ENCRYPTED.model_copy(update={"assessment": "unsupported"})
        catalog = assertions(rejected, subjects=(self.STORE,))
        model = _with_encryption("none")
        ground = Ground(
            kind="unknown-attribute", element_id=ORDERS, attribute="encryption_at_rest"
        )
        draft = sample_draft("S-01", grounds=[ground])

        (view,) = critic_view(
            [draft],
            only=None,
            repaired=(),
            unverified=(),
            graph=RecordGraph.of_projected(model, catalog),
        )
        rendered = render_catalog(
            evidence_catalog(model, catalog), RecordGraph.of_projected(model, catalog)
        )

        (fact,) = view["held_open_facts"]
        assert fact["says"] == ground_gloss(
            ground, RecordGraph.of_projected(model, catalog)
        )
        assert f"| `{self.UNKNOWN_REF}` | {fact['says']} |" in rendered

    def test_the_critic_gets_no_words_for_an_unstated_field(self):
        ground = Ground(
            kind="unknown-attribute", element_id=ORDERS, attribute="encryption_at_rest"
        )
        (view,) = critic_view(
            [sample_draft("S-01", grounds=[ground])],
            only=None,
            repaired=(),
            unverified=(),
            graph=RecordGraph.of_projected(_with_encryption(UNKNOWN), None),
        )

        assert "held_open_facts" not in view

    def test_a_claim_on_the_unknown_field_has_no_issue(self):
        rejected = self.ENCRYPTED.model_copy(update={"assessment": "unsupported"})
        catalog = assertions(rejected, subjects=(self.STORE,))
        ground = Ground(
            kind="unknown-attribute", element_id=ORDERS, attribute="encryption_at_rest"
        )
        claim = sample_draft("S-01", grounds=[ground])

        assert (
            graph_ground_issues(
                [claim], RecordGraph.of_projected(_with_encryption("none"), catalog)
            )
            == []
        )

    def test_an_answer_of_none_beside_a_hedged_row_keeps_the_absence(self):
        """The neighbour: the answer alone makes the value, so the projection
        writes the absence and qualifies nothing."""
        hedged = self.ABSENCE.model_copy(
            update={"value": UNKNOWN, "reason": "hedged", "explanation": "e"}
        )
        answer = _as_answer(self.ABSENCE, "Orders database: not encrypted.")
        catalog = assertions(hedged, answer, subjects=(self.STORE,))
        offered = evidence_catalog(_with_encryption("none"), catalog)

        assert offered[self.ABSENT_REF].kind == "absent-attribute"

    def test_a_claim_on_the_dropped_absence_is_told_why(self):
        catalog = assertions(self.ABSENCE, self.ENCRYPTED, subjects=(self.STORE,))
        ground = Ground(
            kind="absent-attribute", element_id=ORDERS, attribute="encryption_at_rest"
        )
        claim = sample_draft("S-01", grounds=[ground])

        (issue,) = graph_ground_issues(
            [claim], RecordGraph.of_projected(_with_encryption("none"), catalog)
        )
        assert "whose qualification the field hides" in issue


class TestOneUncheckedRowBesideALead:
    """One unchecked row reads as two compatible rows do beside one absence
    (#2307 N3): the graph contradicts it, so it is an open question and the
    absence is no fact. Beside a field nobody stated, the guard writes a
    qualified unknown and the row stays a cited fact (ADR 0041)."""

    STORE = TestARowTheGraphContradicts.STORE
    ROW = TestADisputedPairUnderARefusedProjection.ENCRYPTED
    ABSENT_REF = TestTheGraphSideOfAContradiction.ABSENT_REF

    def offered(self, field):
        catalog = assertions(self.ROW, subjects=(self.STORE,))
        model, _, offered = prepared_view(_with_encryption(field), catalog)
        return control_text(model.get(ORDERS).encryption_at_rest), offered

    def test_beside_a_stated_absence_it_is_an_open_question(self):
        field, offered = self.offered("none")

        assert field == "none"
        assert self.ABSENT_REF not in offered
        assert offered[assertion_id(self.ROW)].kind == "unknown-assertion"

    def test_beside_a_field_nobody_stated_it_stays_a_cited_fact(self):
        field, offered = self.offered(UNKNOWN)

        assert field.startswith(f"{UNKNOWN}; {UNCHECKED_BECAUSE}")
        assert offered[assertion_id(self.ROW)].kind == "assertion"

    def test_a_row_a_reviewer_supported_closes_the_lead(self):
        supported = self.ROW.model_copy(update={"assessment": "supported"})
        catalog = assertions(supported, subjects=(self.STORE,))
        model, _, offered = prepared_view(_with_encryption("none"), catalog)

        assert control_text(model.get(ORDERS).encryption_at_rest) == "AES-256"
        assert self.ABSENT_REF not in offered

    @pytest.mark.parametrize(
        ("attribute", "predicate", "value"),
        [
            ("exposure", "internet-exposure", "internet-facing"),
            ("trust_zone", "network-membership", "boundary:internal-network"),
        ],
    )
    def test_it_settles_no_exposure_and_no_zone(self, attribute, predicate, value):
        """The guard reads each attribute that a row projects into, and not
        only a control."""
        model = valid_model()
        # An assumption about an unknown attribute is refused by the gate.
        model.assumptions = []
        app = model.processes[0]
        setattr(app, attribute, UNKNOWN)
        zone = Subject(id="boundary:internal-network", type="zone", label="Internal")
        unchecked = row(subject=app.id, predicate=predicate, value=value)
        subjects = (Subject(id=app.id, type="component", label=app.name), zone)

        def held(entry):
            updated, applied = applied_projection(
                model, assertions(entry, subjects=subjects)
            )
            assert len(applied) == 1
            return getattr(updated.processes[0], attribute)

        assert held(unchecked).startswith(UNKNOWN)
        assert held(unchecked.model_copy(update={"assessment": "supported"})) == value


class TestARejectedRow:
    """What the prepared view and the ground check make of a row that carries a
    reviewer's assessment (ADR 0041)."""

    LEAD = f"{FLOW}.authentication"

    def prepared(self, assessment):
        catalog = assertions(
            stated(assessment=assessment, assessor="human:reviewer-1"),
            subjects=(Subject(id=FLOW, type="interaction", label="place order"),),
        )
        graph = test_assertions.TestAGraphAttributeAndItsRowsStatingOpposites()
        model, _, evidence = prepared_view(graph.model("unknown"), catalog)
        (flow,) = model.data_flows
        return control_text(flow.authentication), lead_topics(evidence, catalog)

    @pytest.mark.parametrize("assessment", ["unsupported", "unresolved"])
    def test_a_rejected_mechanism_leaves_its_lead_open(self, assessment):
        held, leads = self.prepared(assessment)

        assert held.startswith("unknown; a reviewer set")
        assert stated().value not in held
        assert self.LEAD in leads

    def test_a_supported_mechanism_closes_its_lead(self):
        held, leads = self.prepared("supported")

        assert held == stated().value
        assert self.LEAD not in leads

    def test_a_claim_on_a_rejected_row_has_a_ground_issue(self):
        rejected = row(assessment="unsupported", assessor="human:reviewer-1")
        grounds = [Ground(kind="assertion", assertion=assertion_id(rejected))]
        claim = sample_draft("S-01", grounds=grounds)

        assert (
            graph_ground_issues(
                [claim], RecordGraph.of_projected(valid_model(), assertions(row()))
            )
            == []
        )
        assert graph_ground_issues(
            [claim], RecordGraph.of_projected(valid_model(), assertions(rejected))
        )

    def test_a_claim_beside_a_rejected_answer_loses_its_ground(
        self, refused_projection
    ):
        """An answer makes the value, so the graph's ``none`` holds no row open
        and a claim may cite the source row beside the answer. With the answer
        rejected, the source row alone states the opposite of the ``none``, and
        the row is open."""
        source = stated()
        said = "Place order: a client certificate."
        grounds = [Ground(kind="assertion", assertion=assertion_id(source))]
        claim = sample_draft("S-01", grounds=grounds)
        graph = test_assertions.TestAGraphAttributeAndItsRowsStatingOpposites()

        def issues(**assessed):
            answer = _as_answer(source, said, value="a client certificate", **assessed)
            catalog = assertions(
                answer,
                source,
                subjects=(Subject(id=FLOW, type="interaction", label="place order"),),
            )
            model, _, _ = prepared_view(graph.model("none"), catalog)
            return graph_ground_issues(
                [claim], RecordGraph.of_projected(model, catalog)
            )

        assert issues() == []
        (issue,) = issues(assessment="unsupported", assessor="human:reviewer-1")
        assert "leaves that row open" in issue
