"""A Claim has one record of facts (ADR 0180, section 7).

``fact_record`` resolves each fact that a ruled Claim rests on or waits on,
with the role of the fact in the record, and holds each settled ground. Each
reader that joins the grounds of a Claim with the facts that it waits on reads
this record.
"""

from __future__ import annotations

from typing import get_args

from katra.claims import Ground, UnknownRef, Verdict
from katra.fact_answers import FactRecord, FactRole, fact_record
from tests.factories import sample_threat

GROUND = UnknownRef(element_id="store:orders-db", attribute="encryption_at_rest")
WHOLE = UnknownRef(element_id="store:orders-db", question="audit-evidence")
ACTOR = WHOLE.model_copy(update={"facets": ["records-actor"]})
FLOW = UnknownRef(
    element_id="flow:process:web-app>store:orders-db>store-order",
    attribute="encryption_in_transit",
)


def _claim():
    """A Claim with a ground, a related unknown with facets, and a related
    unknown without facets."""
    return sample_threat(
        grounds=[
            Ground(
                kind="unknown-attribute",
                element_id=GROUND.element_id,
                attribute=GROUND.attribute,
            )
        ],
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[ACTOR, FLOW],
        ),
    )


SETTLED = Ground(
    kind="absent-attribute",
    element_id="store:orders-db",
    attribute="authentication",
)


def test_each_ground_of_a_claim_is_open_or_settled():
    """An open ground is a fact of the role ``ground``, as the question that
    asks it. A settled ground is in ``settled``, as ``Claim.grounds`` names
    it. A related unknown is a ``related-unknown``."""
    claim = sample_threat(
        grounds=[
            SETTLED,
            Ground(
                kind="unknown-attribute",
                element_id=GROUND.element_id,
                attribute=GROUND.attribute,
            ),
        ],
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[FLOW],
        ),
    )
    record = fact_record(claim, {})
    assert record.settled == (SETTLED,)
    assert record.of("ground") == [GROUND]
    assert record.of("related-unknown") == [FLOW]


def test_a_claim_with_no_open_fact_holds_each_ground_as_settled():
    """A Claim whose grounds cite no open fact holds each of its grounds, in
    the order of the Claim, and no fact."""
    claim = sample_threat()
    record = fact_record(claim, {})
    assert record.settled == tuple(claim.grounds)
    assert record.facts == ()


def _roles(record: FactRecord) -> list[tuple[FactRole, tuple[object, ...], list[str]]]:
    return [(fact.role, fact.ref.key, fact.ref.facets) for fact in record.facts]


def test_each_fact_of_a_claim_holds_its_role():
    """A cited ground is a ``ground``. Each fact of the verdict is a
    ``related-unknown``. Each facet that a related unknown of a Question Kind
    names is a ``part``; a related unknown without facets has no part."""
    assert _roles(fact_record(_claim(), {})) == [
        ("ground", GROUND.key, []),
        ("related-unknown", ACTOR.key, ["records-actor"]),
        ("related-unknown", FLOW.key, []),
        ("part", WHOLE.key, ["records-actor"]),
    ]


def test_a_related_unknown_with_no_facet_of_its_kind_has_each_part():
    """A Question Kind that a related unknown names with no facet has each of
    its facets as a part, in the order of the kind."""
    claim = sample_threat(
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[WHOLE],
        )
    )
    parts = [ref.facets for ref in fact_record(claim, {}).of("part")]
    assert parts == [["records-actor"], ["record-protected"]]


def test_a_reference_to_an_open_row_reads_as_the_fact_it_asks():
    """Each reference to an open row reads through the routes of
    ``fact_routes``."""
    row = UnknownRef(assertion="a1")
    claim = sample_threat(
        verdict=Verdict(
            status="needs-info",
            reason="The sources do not state this.",
            related_unknowns=[row],
        )
    )
    assert fact_record(claim, {"a1": FLOW}).of("related-unknown") == [FLOW]


#: The one reader of each role, on a record of the claim of :func:`_claim`.
ROLE_READERS = {
    "ground": lambda record: record.of("ground"),
    "related-unknown": lambda record: record.of("related-unknown"),
    "part": lambda record: record.needs(),
}


def test_each_role_has_a_reader():
    """The roles are a closed set, and a reader reads each one: the facts of
    the role, and for a part the facets that a finding needs of each fact
    that it waits on. A record without the facts of a role gives its reader a
    different result."""
    record = fact_record(_claim(), {})
    assert set(ROLE_READERS) == set(get_args(FactRole))
    for role, reader in ROLE_READERS.items():
        left = FactRecord(
            tuple(fact for fact in record.facts if fact.role != role),
            record.settled,
        )
        assert reader(left) != reader(record), role
    assert record.needs() == {ACTOR.key: ("records-actor",), FLOW.key: ()}
